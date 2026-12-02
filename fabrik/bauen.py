"""Video-Bauer, Probelauf 1: Skript (JSON) -> Stimme -> Untertitel -> Short.

Misst jede Stufe, damit klar wird, was ein Video an Rechenzeit kostet
(KONZEPT.md, Abschnitt 5a: Rechenminuten je Video = m).

Bausteine (alle kostenlos, gewerblich frei):
  Stimme      Kokoro-82M (Apache 2.0) ueber kokoro-onnx
  Zeitmarken  faster-whisper (MIT) - Wort fuer Wort
  Bild/Ton    Pillow + ffmpeg

Aufruf:  python fabrik/bauen.py skripte/probe.json ausgabe/
"""
import json, math, os, re, sys, time, subprocess, wave, colorsys, shutil, hashlib
from PIL import ImageFilter
from pathlib import Path

import numpy as np
import prompts
import dramaturgie
import bildplan
import motivbudget
import parallax
import tierlist
import ton as audioqualitaet
from PIL import Image, ImageDraw, ImageFont

B, H, FPS = 1080, 1920, 30
# Montserrat (SIL OFL, gewerblich frei) liegt im Projekt - GEMELDET: DejaVu
# wirkte „sehr unprofessionell".
SCHRIFTEN = Path(__file__).resolve().parent.parent / 'schriften'
SCHRIFT = str(SCHRIFTEN / 'Montserrat-ExtraBold.ttf')
TITEL_SCHRIFT = str(SCHRIFTEN / 'Montserrat-Black.ttf')
zeiten = {}
# Soundeffekte (CC0, Freesound ueber Openverse; Quellen in sfx/LIZENZ.md).
# GEMESSEN 04.10.2026 am Vorbild (alan.buildz): 15 Schnitte in 58 s, im Einstieg
# 4 in 3 s - bei uns stand ein Bild 5-10 s. Profi-Shorts setzen ein „Whoosh"
# auf jeden Schnitt und ein „Pop", wenn etwas Neues erscheint.
SFX = Path(__file__).resolve().parent.parent / 'sfx'
# Ruhige Bewegung auf Illustrationen; Bildwechsel folgen inhaltlichen Beats.
GEMINI_FAKTOR = 1.0  # zuletzt angewandtes Gemini-Tempo (gemini_ton), fuer messung.json
ZOOM = '1+0.035*min(on/{n},1)'
HOOK_ZOOM = '1+0.10*min(on/{n},1)'  # Hook-Bild 28.10.2026: deutlich sichtbare Fahrt
HOOK_TEXT_S = 2.0  # so lange steht der gesprochene Hook gross in der Bildmitte
ARCHIV_MAX = 4  # Archivclips je Short (29.10.2026: Mischung, Motivzahl bleibt)
# Nutzer 31.10.2026: Zeichentrick-/Comedy-Clips, "2-4 je Short" - Gags dosiert, sonst wirkt es albern. Jeder Versuch
# kostet bis zu 4 Filme x (6 Standbilder + 1 KI-Anfrage); WITZ_VERSUCHE begrenzt die Bauzeit.
WITZ_MAX = 2
# Nutzer 09.11.2026: "Es gibt keine Clips bei den Business-Videos." GEMESSEN: Shein-Short 42602390712 0 Clips (10 Filme,
# Noten 0-4), Amazon-Short 42585619814 1 Clip. Fast alle Kandidaten passen nicht - mehr Einstellungen versuchen lassen.
WITZ_VERSUCHE = 6
# Bedien- und Technikschritte: dazu passt kein Cartoon (31.10.: "about menu" -> Noten 1-3, alle Versuche verbraucht)
WITZ_TECHNIK = re.compile(r'\b(menu|settings?|click|tap|button|install\w*|command|terminal|code|adb|developer|'
                          r'build number|toggle|enable|disable|download|api|key|github|repo\w*|prompt)\b', re.I)


def clip_max(shots, hochformat):
    """Clips je Video: Short ARCHIV_MAX, Langvideo etwa jede 8. Einstellung (Netflix-Langvideo: 94 Einstellungen)."""
    return ARCHIV_MAX if hochformat else max(ARCHIV_MAX, shots // 8)


def witz_max(shots, hochformat):
    return WITZ_MAX if hochformat else max(WITZ_MAX, shots // 20)
CLIP_NOTE_MIN = 7  # Stockclip-Auswahl wie archivclip.MIN_NOTE (30.10.2026)
ZOOM_KARTE_MAX = 1.10  # 28.10.2026 Nutzer: "kein Motion" - vorher 1.06 bei +1,2 %/s kaum sichtbar
ZOOM_KARTE = f'min(1+0.001*on,{ZOOM_KARTE_MAX})'  # je Bild bei 30 fps: +3 %/s, nach gut 3 s am Ende
LAYOUT = {}


def format_setzen(art='short'):
    """Getrennte Satzspiegel; alle Medien behalten ihr Seitenverhaeltnis."""
    global B, H
    if art not in ('short', 'lang'):
        raise ValueError('Unbekanntes Videoformat')
    B, H = (1920, 1080) if art == 'lang' else (1080, 1920)
    LAYOUT.clear()
    LAYOUT.update({'links': 80, 'rechts': 1840, 'mitte': 960, 'titel_y': 46,
                   'titel_font': 56, 'progress_y': 220, 'platz_y': 255, 'name_y': 355,
                   'karte': (80, 420, 1320, 840), 'foto': (80, 220, 1320, 840),
                   # GEMELDET 09.10.2026: Motiv gross und mittig (80 % Breite, 16:9) statt links
                   # in 1240x620 mit leerer rechter Haelfte.
                   'gross': (192, 108, 1728, 972),
                   'akzent_y': 540, 'akzent_x': 1610, 'akzent_breite': 420,
                   'untertitel_y': 965, 'mini': (80, 270, 500, 405)}
                  if art == 'lang' else
                  {'links': 72, 'rechts': 900, 'mitte': 486, 'titel_y': 190,
                   'titel_font': 72, 'progress_y': 414, 'platz_y': 455, 'name_y': 605,
                   'karte': (72, 700, 900, 1180), 'foto': (48, 260, 960, 1180),
                   'gross': (90, 300, 990, 1700),
                   'akzent_y': 1250, 'untertitel_y': 1420, 'mini': (72, 480, 492, 650)})


format_setzen()


def akzent_farbe(s):
    wert = s.get('titel_farbe', '#20D2BE')
    if not isinstance(wert, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', wert):
        wert = '#20D2BE'
    return tuple(int(wert[i:i + 2], 16) for i in (1, 3, 5))


def einpassen(groesse, zone):
    x1, y1, x2, y2 = zone
    faktor = min((x2 - x1) / groesse[0], (y2 - y1) / groesse[1])
    w, h = max(1, int(groesse[0] * faktor)), max(1, int(groesse[1] * faktor))
    return (x1 + (x2 - x1 - w) // 2, y1 + (y2 - y1 - h) // 2, w, h)


def text_font(text, maximum=58, minimum=32, breite=None):
    breite = breite or LAYOUT['rechts'] - LAYOUT['links'] - 32
    for g in range(maximum, minimum - 1, -2):
        f = schrift(g)
        if f.getlength(text) <= breite:
            return f
    raise ValueError('Bildtext zu lang fuer lesbare Darstellung')


def bildtext_layout(text, profil=None):
    """Lange Videos: lesbarer Detail-Akzent neben dem Originalmaterial."""
    maximum = 50 if B > H else 60
    breite = LAYOUT.get('akzent_breite', LAYOUT['rechts'] - LAYOUT['links'] - 32)
    zeilen = [text]
    if B > H and schrift(maximum).getlength(text) > breite:
        woerter = text.split()
        if len(woerter) > 1:
            schnitt = min(range(1, len(woerter)), key=lambda i: max(
                schrift(maximum).getlength(' '.join(woerter[:i])),
                schrift(maximum).getlength(' '.join(woerter[i:]))))
            zeilen = [' '.join(woerter[:schnitt]), ' '.join(woerter[schnitt:])]
    f = text_font(max(zeilen, key=lambda z: schrift(maximum).getlength(z)), maximum, breite=breite)
    y = 1220 if profil == 'hoch' and H > B else LAYOUT['akzent_y']
    return f, zeilen, LAYOUT.get('akzent_x', LAYOUT['mitte']), y


SYNTH_KLAENGE = ('ausloeser', 'tippen')


def synth_klang(name, rate):
    """Selbst erzeugte Effekte - eigenes Werk, keine Lizenzfrage, immer gleich (fester Zufallskeim).
    Nutzerhinweis 10.10.2026 (TikTok-Analyse erfolgreicher Erklaervideos): Kamera-Ausloeser, wenn
    ein Screenshot erscheint; Tipp-Geraeusch zum Titel."""
    zufall = np.random.default_rng(7)

    def klick(dauer_s, hell, abkling_s, lautst):
        n = int(rate * dauer_s)
        t = np.arange(n) / rate
        rauschen = zufall.standard_normal(n).astype(np.float32)
        if hell:  # Hochpass erster Ordnung: metallisch statt dumpf
            rauschen = np.diff(rauschen, prepend=0.0).astype(np.float32)
        return (rauschen * np.exp(-t / abkling_s) * lautst).astype(np.float32)
    if name == 'ausloeser':  # Verschluss auf (hell) und zu (etwas dumpfer), 70 ms Abstand
        x = np.zeros(int(rate * 0.25), dtype=np.float32)
        a, b = klick(0.06, True, 0.008, 0.9), klick(0.08, False, 0.015, 0.6)
        x[:len(a)] += a
        x[int(rate * 0.07):int(rate * 0.07) + len(b)] += b
    else:  # tippen: 9 Anschlaege mit wechselndem Abstand und wechselnder Staerke
        x = np.zeros(int(rate * 1.0), dtype=np.float32)
        pos = 0.0
        for _ in range(9):
            k = klick(0.04, True, 0.006, float(zufall.uniform(0.35, 0.7)))
            s = int(pos * rate)
            x[s:s + len(k)] += k[:len(x) - s]
            pos += float(zufall.uniform(0.07, 0.11))
    spitze = float(np.max(np.abs(x))) or 1.0
    return (x / spitze * 0.8).astype(np.float32)


# Nutzer 09.11.2026: "Musik kann ich fuer Shorts selber machen (TikTok), das kannst du weglassen - aber beim
# Langvideo einfuegen und bisschen lauter drehen." Shorts ohne Musikbett (der Nutzer legt Trendmusik in der App
# darueber), Langvideos mit Musik etwa +3 dB (0.10 -> 0.14, Obergrenze 0.15 bleibt; Sidechain senkt sie unter der Stimme).
MUSIK_PEGEL_LANG = 0.14


# Nutzer 02.12.2026: Business "Dramatik fehlt"; Gemini kostet -> kostenlos ueber Musik, aber nur im Langvideo (Shorts:
# Musik legt der Nutzer in TikTok). Begriffe am 02.12. bei Openverse geprueft (je 5-6 freie Treffer, CC0/CC BY).
# Hier statt im Kanalprofil: kanaele/*.json und Skripte stecken im Vorrats-Schluessel.
DRAMA_MUSIK = {'Business Origin Stories': ['dark cinematic tension', 'epic dramatic orchestral',
                                           'dramatic cinematic trailer']}


def musik_suchen(s):
    if dramaturgie.videoformat(s) == 'lang' and s.get('kanal') in DRAMA_MUSIK:
        return DRAMA_MUSIK[s['kanal']]
    return s.get('musik_suche') or ['calm ambient background']


def musik_an(s):
    return bool(s.get('musik', dramaturgie.videoformat(s) == 'lang'))


def musik_standardpegel(s):
    return MUSIK_PEGEL_LANG if dramaturgie.videoformat(s) == 'lang' else 0.1


def effekte_spur(ereignisse, laenge_s, rate, ziel, glitch=False, geraeusche=()):
    """Tonspur nur mit Effekten: [(sekunde, 'whoosh'|'pop'), ...]. Whoosh-Varianten
    wechseln sich ab (immer derselbe Klang wirkt billig). Begrenzte kurze Effekte,
    deutlich unter der Stimme. geraeusche: [(sekunde, mp3-Pfad)] passend zur Szene."""
    lade = {}
    spur_geraeusche = []
    for sek, pfad in geraeusche:
        try:
            roh = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(pfad), '-t', '2', '-f', 'f32le',
                                  '-ac', '1', '-ar', str(rate), '-'], capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            continue
        x = audioqualitaet.effekt(np.frombuffer(roh, dtype=np.float32), 'geraeusch', rate)
        aus_n = min(len(x), int(rate * 0.3))  # weich ausklingen statt hart abgeschnitten
        if aus_n:
            x[-aus_n:] *= np.linspace(1, 0, aus_n, dtype=np.float32)
        if 0 <= sek < laenge_s and len(x):
            spur_geraeusche.append((int(sek * rate), x))
    def klang(name):
        if name in SYNTH_KLAENGE and name not in lade:
            lade[name] = audioqualitaet.effekt(synth_klang(name, rate), name, rate)
        if name not in lade:
            roh = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(SFX / f'{name}.mp3'), '-f', 'f32le',
                                  '-ac', '1', '-ar', str(rate), '-'], capture_output=True, check=True).stdout
            x = np.frombuffer(roh, dtype=np.float32)
            lade[name] = audioqualitaet.effekt(x, name if not name.startswith('whoosh') else 'whoosh', rate)
        return lade[name]
    spur = np.zeros(int(laenge_s * rate) + rate, dtype=np.float32)
    whooshs = sorted(p.stem for p in SFX.glob('whoosh_*.mp3'))
    n = 0
    for sek, art in audioqualitaet.ereignisse(ereignisse, laenge_s):
        if art == 'whoosh':
            if not whooshs:
                continue
            # GEMESSEN (Vorbild Kien Nguyen): mehrere Effektarten uebereinander;
            # im KI-Kanal jeder 3. Schnitt ein digitales Glitch statt Whoosh.
            x = klang('glitch' if glitch and n % 3 == 2 else whooshs[n % len(whooshs)]); n += 1
            start = int(max(0, sek - 0.25) * rate)  # das Rauschen kommt kurz VOR dem Schnitt
        elif art == 'riser':  # Spannung: endet genau beim Ereignis
            x = klang('riser')
            ende_riser = int(sek * rate)
            if len(x) > ende_riser:
                x = x[-ende_riser:].copy()
                fade = min(len(x), max(1, int(rate * 0.005)))
                x[:fade] *= np.linspace(0, 1, fade)
            start = ende_riser - len(x)
        else:
            x = klang(art)
            start = int(sek * rate)
        ende = min(len(spur), start + len(x))
        spur[start:ende] += x[:ende - start]
    for start, x in spur_geraeusche:
        ende = min(len(spur), start + len(x))
        spur[start:ende] += x[:ende - start]
    spur = audioqualitaet.begrenzen(spur)
    with wave.open(str(ziel), 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(spur, -1, 1) * 32767).astype(np.int16).tobytes())


def messen(name):
    """Stufe stoppen: with messen('stimme'): ..."""
    class _M:
        def __enter__(self): self.t = time.time()
        def __exit__(self, *a): zeiten[name] = round(time.time() - self.t, 1)
    return _M()


def schrift(groesse, datei=None):
    return ImageFont.truetype(datei or SCHRIFT, groesse)


def hintergrund(nr):
    """Farbverlauf - Rueckfall, wenn kein Clip gefunden wurde."""
    farbton = (nr * 0.17) % 1.0
    oben = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(farbton, 0.55, 0.30))
    unten = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(farbton, 0.65, 0.08))
    verlauf = np.linspace(0, 1, H)[:, None, None]
    arr = (np.array(oben) * (1 - verlauf) + np.array(unten) * verlauf).astype(np.uint8)
    return Image.fromarray(np.repeat(arr, B, axis=1)).convert('RGBA')


def schrift_text(img, xy, text, f, farbe=(255, 255, 255), rand=3):
    """Text mit weichem Schatten und duennem Rand. GEMELDET: dicke schwarze
    Raender (7 px, DejaVu) wirkten „sehr unprofessionell"."""
    schatten = Image.new('RGBA', img.size, (0, 0, 0, 0))
    ImageDraw.Draw(schatten).text((xy[0] + 4, xy[1] + 6), text, font=f, fill=(0, 0, 0, 200),
                                  stroke_width=rand + 4, stroke_fill=(0, 0, 0, 200))
    img.alpha_composite(schatten.filter(ImageFilter.GaussianBlur(10)))
    ImageDraw.Draw(img).text(xy, text, font=f, fill=farbe, stroke_width=rand, stroke_fill=(0, 0, 0))


def titel_zeichen(titel):
    """Anzahl sichtbarer Zeichen des Titels (ohne Betonungs-Sternchen) - Massstab der Tipp-Animation."""
    return sum(len(w.strip('*')) for zeile in titel for w in zeile.split(' '))


def titel_zeichnen(img, titel, akzent, zeichen=None):
    """Titel: zwei Zeilen im Short, eine im Querformat, Schluesselwoerter farbig; die
    Groesse passt sich an (Probelauf 1: Zeile 2 war breiter als das Bild).
    zeichen: nur die ersten N Buchstaben (Tipp-Animation) - Lage und Groesse wie beim
    fertigen Titel, damit nichts springt."""
    d = ImageDraw.Draw(img)
    y = LAYOUT['titel_y']
    if B > H:
        titel = [' '.join(titel)]
    rest = math.inf if zeichen is None else zeichen
    for zeile in titel:
        teile = [(w, w.strip('*') != w) for w in zeile.split(' ')]
        groesse = LAYOUT['titel_font']
        while True:
            f = schrift(groesse, TITEL_SCHRIFT)
            breite = sum(d.textlength(w.strip('*') + ' ', font=f) for w, _ in teile)
            if breite <= LAYOUT['rechts'] - LAYOUT['links'] - 24:
                break
            if groesse <= 32:
                raise ValueError('Titel zu lang fuer den Satzspiegel')
            groesse -= 4
        x = LAYOUT['mitte'] - breite / 2
        for w, betont in teile:
            buchstaben = w.strip('*')
            sichtbar = buchstaben if rest >= len(buchstaben) else buchstaben[:max(0, int(rest))]
            if sichtbar:
                schrift_text(img, (x, y), sichtbar + ' ', f, akzent if betont else (255, 255, 255))
            rest -= len(buchstaben)
            x += d.textlength(buchstaben + ' ', font=f)
        y += groesse + 22


def musik_holen(suchen):
    """Hintergrundmusik ueber Openverse (offizielle, kostenlose Suche nach frei
    lizenzierten Werken, u. a. Jamendo und Freesound).
    GEMELDET: „Brauchen die Videos keine Hintergrundmusik?" - und die Musik soll
    fuer YouTube UND TikTok gelten. GEPRUEFT 03.10.2026: YouTube-Audio-Library-
    Stuecke duerfen meist nur auf YouTube laufen. Darum nur CC0 und CC BY
    (gewerblich, jede Plattform, Kuenstler nennen); KEIN CC BY-SA - das wuerde
    verlangen, das ganze Video unter dieselbe Lizenz zu stellen.
    Gibt (pfad, nennung) oder (None, None) zurueck."""
    import random, urllib.parse, urllib.request
    PIXABAY_CACHE.mkdir(exist_ok=True)
    gesperrt = set(json.loads(MUSIK_SPERRE.read_text(encoding='utf-8'))) if MUSIK_SPERRE.exists() else set()
    for suche in random.sample(suchen, len(suchen)):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request(
                'https://api.openverse.org/v1/audio/?' + urllib.parse.urlencode(
                    {'q': suche + ' instrumental', 'license_type': 'commercial', 'page_size': 20}), headers=WIKI_KENNUNG), timeout=30))
        except Exception as e:
            print('Openverse nicht erreichbar:', str(e)[:120])
            continue
        treffer = [r for r in d.get('results', [])
                   if r.get('license') in ('cc0', 'by') and r.get('url') and r['id'] not in gesperrt
                   and not re.search(r'\b(vocals?|lyrics?|speech|spoken|singing|a cappella)\b',
                                     str(r.get('title', '')), re.I)
                   and 45_000 <= (r.get('duration') or 0) <= 600_000]
        if not treffer:
            continue
        r = random.choice(treffer[:8])  # Abwechslung, aber aus den relevantesten
        ziel = PIXABAY_CACHE / f"musik_{r['id']}.mp3"
        try:
            if not ziel.exists():
                ziel.write_bytes(urllib.request.urlopen(urllib.request.Request(r['url'], headers=WIKI_KENNUNG),
                                                        timeout=60).read())
        except Exception as e:
            print('Musik-Download fehlgeschlagen:', str(e)[:120])
            continue
        lizenz = 'CC0' if r['license'] == 'cc0' else f"CC BY {r.get('license_version', '')}".strip()
        nennung = f"Music: \"{r['title']}\" by {r.get('creator') or 'unknown'} ({lizenz}, via {r.get('source')})"
        print('Musik:', nennung)
        return ziel, {'quelle': 'Musik', 'id': r['id'], 'nennung': nennung, 'seite': r.get('foreign_landing_url', '')}
    return None, None


def geraeusch_holen(suche):
    """Zur Szene passendes Geraeusch (z. B. Kasse, jubelnde Menge) ueber Openverse.

    GEMELDET 07.10.2026: Ton soll fesseln; Codex-Vorgabe: Geraeusche muessen
    inhaltlich passen. Bisher nur 6 allgemeine Effekte (sfx/). GEPRUEFT 07.10.2026:
    Openverse liefert Freesound-Klaenge mit CC0 (z. B. 89 Treffer 'cash register');
    der Filter category=sound_effect lieferte 0 Treffer, darum Quelle+Dauer pruefen.
    Nur CC0: keine Namensnennungspflicht, jede Plattform. Gibt (pfad, nennung) oder
    (None, None) - ein fehlendes Geraeusch kippt nie das Video.
    """
    import urllib.parse, urllib.request
    suche = re.sub(r'[^A-Za-z ]', ' ', str(suche or '')).strip()[:40]
    if len(suche.split()) < 1:
        return None, None
    try:
        d = json.load(urllib.request.urlopen(urllib.request.Request(
            'https://api.openverse.org/v1/audio/?' + urllib.parse.urlencode(
                {'q': suche, 'license': 'cc0', 'page_size': 20}), headers=WIKI_KENNUNG), timeout=20))
        treffer = [r for r in d.get('results', []) if r.get('license') == 'cc0' and r.get('url')
                   and r.get('source') == 'freesound' and 300 <= (r.get('duration') or 0) <= 30_000
                   and not re.search(r'\b(music|song|loop|beat|vocals?|speech)\b', str(r.get('title', '')), re.I)]
        if not treffer:
            return None, None
        r = treffer[0]  # relevantester Treffer: das Geraeusch soll zur Szene passen
        PIXABAY_CACHE.mkdir(exist_ok=True)
        ziel = PIXABAY_CACHE / f"geraeusch_{re.sub(r'[^A-Za-z0-9-]', '', str(r['id']))[:60]}.mp3"
        if not ziel.exists():
            ziel.write_bytes(urllib.request.urlopen(urllib.request.Request(r['url'], headers=WIKI_KENNUNG),
                                                    timeout=30).read())
        nennung = f"Sound: \"{r.get('title', '')}\" by {r.get('creator') or 'unknown'} (CC0, via Freesound)"
        print('Geraeusch:', suche, '->', nennung[:100])
        return ziel, nennung
    except Exception as e:
        print('Geraeusch nicht geholt:', str(e)[:120])
        return None, None


def foto_fuer(bilder, satz, benutzt):
    """KI waehlt aus den freien Wikipedia-Fotos das zum Satz passende (oder
    keins). Jedes Foto hoechstens einmal je Video."""
    import urllib.request, hashlib
    frei = [b for b in bilder if b['titel'] not in benutzt]
    if not frei or not os.environ.get('GEMINI_API_KEY'):
        return None, None
    try:
        from skript import gemini, SEHEN
        # GEMESSEN (Nintendo-Lauf): Nur die ersten 8 von 32 Fotos wurden
        # gezeigt - alphabetisch Buerogebaeude und Game Boys; „Nintendo 1889"
        # und „NintendoCards" kamen nie dran -> Stock-Clips (Autobahn, Naeherei).
        # Jetzt: Vorauswahl ueber alle Titel/Beschreibungen, dann Vorschau.
        liste = '\n'.join(f"{n}: {b['titel'][5:]} - {b['beschreibung'][:120]}" for n, b in enumerate(frei))
        vor, _ = gemini(prompts.DATEN + f'Shortlist photos for this narration: {json.dumps(satz)}. '
                        'Match the actual person, product, place and period in the captions; do not choose '
                        'a modern company photo to represent its founding. Give at most 4 unique integer '
                        f'indices, best first; empty list if none clearly fits. Indexed metadata:\n{liste}',
                        {'type': 'OBJECT', 'properties': {'nummern': {'type': 'ARRAY', 'items': {'type': 'INTEGER'}}},
                         'required': ['nummern']}, temperatur=0.1,
                        modelle=SEHEN)
        frei = [frei[n] for n in dict.fromkeys(vor['nummern'])
                if type(n) is int and 0 <= n < len(frei)][:4]
        if not frei:
            return None, None
        vorschau = [urllib.request.urlopen(urllib.request.Request(b['klein'], headers=WIKI_KENNUNG),
                                           timeout=20).read() for b in frei]
        wahl, _ = gemini(
            prompts.auswahl('foto', satz, len(vorschau),
                [{'index': i, 'title': b['titel'], 'caption': b['beschreibung'][:500]}
                 for i, b in enumerate(frei)], regel_text(), 'lang' if B > H else 'short'),
            {'type': 'OBJECT', 'properties': {'nummer': {'type': 'INTEGER'}}, 'required': ['nummer']},
            temperatur=0.1, bilder=vorschau, modelle=SEHEN)
        n = wahl['nummer']
        if type(n) is not int or not 0 <= n < len(frei):
            return None, None
        b = frei[n]
        ziel = PIXABAY_CACHE / f"foto_{hashlib.sha1(b['gross'].encode()).hexdigest()[:12]}.jpg"
        if not ziel.exists():
            ziel.write_bytes(urllib.request.urlopen(urllib.request.Request(b['gross'], headers=WIKI_KENNUNG),
                                                    timeout=60).read())
        Image.open(ziel).convert('RGB').save(ziel, 'JPEG', quality=92)  # einheitlich JPEG
        benutzt.add(b['titel'])
        return ziel, {'quelle': 'Wikimedia Commons', 'seite': b['seite'], 'von': b['autor'], 'lizenz': b['lizenz']}
    except Exception as e:
        print('Fotowahl nicht moeglich:', str(e)[:120])
        return None, None


# Nutzer 06.11.2026: "bei Nintendo, Sony ... sahen die Figuren nicht wie Japaner aus, sondern wie westliche Leute".
# Ort und Epoche standen im Auftrag, die Herkunft der Menschen nicht - das Modell malte Standard-Westler. Der erste Satz
# des Wikipedia-Artikels nennt sie ("Casio ... is a Japanese multinational ..."); main() setzt LEUTE je Bau.
HERKUNFT = re.compile(r'\b(?:is|was) an? (?:[A-Za-z-]+ ){0,3}?(Japanese|South Korean|Korean|Chinese|Taiwanese|'
                      r'Indian|German|French|Italian|Spanish|Swedish|Danish|Norwegian|Finnish|Swiss|Dutch|Belgian|'
                      r'Austrian|British|English|Scottish|Irish|American|Canadian|Mexican|Brazilian|Australian|'
                      r'Israeli|Turkish|Russian|Nigerian|South African|Indonesian|Thai|Vietnamese|Kenyan|Ghanaian|Egyptian|'
                      r'Ethiopian|Moroccan|Tanzanian|Ugandan|Rwandan|Senegalese|Ivorian|Pakistani|Bangladeshi|'
                      r'Sri Lankan|Nepali|Filipino|Malaysian|Singaporean|Saudi|Emirati|Qatari|Iranian|Lebanese|'
                      r'Argentine|Chilean|Colombian|Peruvian|Venezuelan|Cuban|Jamaican|Polish|Greek|Portuguese|'
                      r'Ukrainian|Czech|Hungarian|Romanian|New Zealand)\b')
LAND = {'Japan': 'Japanese', 'South Korea': 'South Korean', 'China': 'Chinese', 'Taiwan': 'Taiwanese', 'India': 'Indian', 'Germany': 'German', 'France': 'French', 'Italy': 'Italian', 'Spain': 'Spanish', 'Sweden': 'Swedish', 'Denmark': 'Danish', 'Norway': 'Norwegian', 'Finland': 'Finnish', 'Switzerland': 'Swiss', 'the Netherlands': 'Dutch', 'Netherlands': 'Dutch', 'Belgium': 'Belgian', 'Austria': 'Austrian', 'the United Kingdom': 'British', 'England': 'English', 'Scotland': 'Scottish', 'Ireland': 'Irish', 'the United States': 'American', 'Canada': 'Canadian', 'Mexico': 'Mexican', 'Brazil': 'Brazilian', 'Australia': 'Australian', 'Israel': 'Israeli', 'Turkey': 'Turkish', 
    'Nigeria': 'Nigerian', 'South Africa': 'South African', 'Kenya': 'Kenyan', 'Ghana': 'Ghanaian', 
    'Egypt': 'Egyptian', 'Ethiopia': 'Ethiopian', 'Morocco': 'Moroccan', 'Rwanda': 'Rwandan', 
    'Pakistan': 'Pakistani', 'Bangladesh': 'Bangladeshi', 'Indonesia': 'Indonesian', 'Thailand': 'Thai', 
    'Vietnam': 'Vietnamese', 'the Philippines': 'Filipino', 'Malaysia': 'Malaysian', 'Singapore': 'Singaporean', 
    'Saudi Arabia': 'Saudi', 'the United Arab Emirates': 'Emirati', 'Dubai': 'Emirati', 'Qatar': 'Qatari', 
    'Argentina': 'Argentine', 'Chile': 'Chilean', 'Colombia': 'Colombian', 'Peru': 'Peruvian', 
    'Russia': 'Russian', 'Poland': 'Polish', 'Greece': 'Greek', 'Portugal': 'Portuguese'}
LAND_IN = re.compile(r'\b(?:founded|headquartered|based|established) in (?:[A-Z][A-Za-z]+, )?(' + '|'.join(sorted(LAND, key=len, reverse=True)) + r')\b')
LEUTE = ''


def herkunft_leute(s):
    """Nationalitaet aus dem ersten Wikipedia-Beleg der Geschichte ('' wenn unbekannt oder kein Story-Kanal)."""
    if kanalprofil(s).get('quelle') != 'wikipedia':
        return ''
    for b in s.get('belege') or []:
        if isinstance(b, dict) and 'wikipedia.org' in str(b.get('url', '')):
            m = HERKUNFT.search(str(b.get('text', ''))[:400])
            if m:
                return m.group(1)
            m = LAND_IN.search(str(b.get('text', ''))[:600])
            if m:
                return LAND[m.group(1)]
    return ''


PRODUKTFOTOS = {}  # Wikipedia-Artikel -> freie Commons-Fotos (einmal je Bau abgefragt)


def produkt_foto(s, satz, benutzt, ziel):
    """Echtes freies Foto aus dem Wikipedia-Artikel der Geschichte, mit dem Malfilter „Gemalt+" - als Ersatz,
    wenn die KI-Malerei fuer eine Einstellung scheitert. (pfad, quelle) oder (None, None).

    GEMESSEN 05.11.2026 (Business Casio, Laeufe 42010782370/42016448883): 87 gemalte Bilder zu Recht verworfen
    (Kauderwelsch-Schrift 37, Haende 24, falsche Epoche 13 - „Rechner von 1949 mit LCD"); Einstellung 1 bestand
    nie, das Video brach ab. Commons hat genau diese Produkte (Casio 14-A CC0, Casio Mini CC BY-SA).
    Nutzer 05.11.2026 nach Probe in Telegram: „Ersatzbilder sind okay, kannst die verwenden"."""
    import trends
    import archivclip
    namen = [n for n in _wiki_artikel(s)] or [str(s.get('thema') or '').split(':')[0]]
    bilder = []
    for name in namen[:2]:
        if name not in PRODUKTFOTOS:
            PRODUKTFOTOS[name] = trends.wiki_bilder(name) if name else []
        bilder += PRODUKTFOTOS[name]
    foto, fq = foto_fuer(bilder, satz, benutzt)
    if not foto:
        return None, None
    try:
        import cv2
        f = cv2.imread(str(foto))
        cv2.imwrite(str(ziel), archivclip.gemalt(f), [cv2.IMWRITE_JPEG_QUALITY, 92])
    except Exception as e:
        print('Produktfoto nicht gemalt:', type(e).__name__)
        return None, None
    # CC BY-SA verlangt, Aenderungen anzugeben
    return Path(ziel), dict(fq, nennung=f"{fq.get('von') or 'unknown'}, {fq.get('lizenz')}, via Wikimedia Commons "
                                       '(painted filter applied)')


# Nutzer 06.11.2026: "einen originalen Typ Bild founder nimmt und das bemalt - rechtlich okay". Zugesagt: nur als
# PORTRAET, wenn der Satz die Person nennt (nie in erfundener Handlung), nur gemeinfrei/CC0/CC BY - CC BY-SA verlangt
# fuer die bemalte Fassung dieselbe Lizenz und bleibt draussen. Hoechstens PORTRAET_MAX je Video.
PORTRAET_MAX = 2
PORTRAETS = {'genutzt': 0}
PERSON = re.compile(r"\b([A-Z][a-z]+(?:[ -][A-Z][a-z]+){1,2})\b")


def lizenz_portraet_ok(lizenz):
    l = re.sub(r'[\s_-]+', ' ', str(lizenz or '').strip().lower())
    return bool(re.match(r'(public domain|pd\b|cc0|cc by( [0-9.]+)?$)', l))


def personen_im_satz(s, satz):
    """Namen aus dem Satz, die auch im Wikipedia-Beleg der Geschichte stehen (keine Firma/Thema)."""
    belege = ' '.join(str(b.get('text', '')) for b in s.get('belege') or []
                      if isinstance(b, dict) and 'wikipedia.org' in str(b.get('url', '')))
    firma = str(s.get('thema') or '').split(':')[0].lower()
    return [n for n in dict.fromkeys(PERSON.findall(satz or ''))
            if n in belege and n.lower() not in firma and firma not in n.lower()]


def gruender_portraet(s, satz, benutzt, ziel):
    """Echtes freies Portraetfoto einer im Satz genannten Person, mit Malfilter. (pfad, quelle) oder (None, None)."""
    if PORTRAETS['genutzt'] >= PORTRAET_MAX:
        return None, None
    import trends
    import archivclip
    for name in personen_im_satz(s, satz)[:2]:
        if name not in PRODUKTFOTOS:
            PRODUKTFOTOS[name] = trends.wiki_bilder(name) if name else []
        # GEMESSEN 13.11.2026 (Rockstar 43433793419): "Hired Guns" (Spieltitel) lieferte ein Adam-Driver-Foto -
        # PERSON erkennt jedes Wortpaar; ein Portraet zaehlt nur, wenn der Dateiname den Nachnamen traegt.
        nachname = name.split()[-1].lower()
        bilder = [b for b in PRODUKTFOTOS[name] if lizenz_portraet_ok(b.get('lizenz'))
                  and nachname in re.sub(r'[_-]+', ' ', str(b.get('titel', ''))).lower()]
        foto, fq = foto_fuer(bilder, f'Portrait photograph of the real person {name}. Narration: {satz}', benutzt)
        if not foto:
            continue
        try:
            import cv2
            cv2.imwrite(str(ziel), archivclip.gemalt(cv2.imread(str(foto))), [cv2.IMWRITE_JPEG_QUALITY, 92])
        except Exception as e:
            print('Portraet nicht gemalt:', type(e).__name__)
            continue
        PORTRAETS['genutzt'] += 1
        return Path(ziel), dict(fq, nennung=f"Portrait of {name}: {fq.get('von') or 'unknown'}, {fq.get('lizenz')}, "
                                            'via Wikimedia Commons (painted filter applied)')
    return None, None


def _wiki_artikel(s):
    import urllib.parse
    aus = []
    for u in s.get('quellen') or []:
        m = re.search(r'wikipedia\.org/wiki/([^?#]+)', str(u))
        if m:
            aus.append(urllib.parse.unquote(m[1]).replace('_', ' '))
    return list(dict.fromkeys(aus))


def mini_karte(karte, platz):
    """Kleine Karte + Platznummer oben, waehrend darunter der Praxis-Clip
    laeuft - so bleibt klar, um welches Werkzeug es geht."""
    k = Image.open(karte).convert('RGB')
    x, y, breite, hoehe = einpassen(k.size, LAYOUT['mini'])
    k = k.resize((breite, hoehe), Image.LANCZOS)
    img = Image.new('RGBA', (B, H), (0, 0, 0, 0))
    schatten = Image.new('RGBA', (B, H), (0, 0, 0, 0))
    ImageDraw.Draw(schatten).rounded_rectangle((x, y + 10, x + breite, y + 10 + k.height), 20, fill=(0, 0, 0, 190))
    img.alpha_composite(schatten.filter(ImageFilter.GaussianBlur(14)))
    maske = Image.new('L', k.size, 0)
    ImageDraw.Draw(maske).rounded_rectangle((0, 0, *k.size), 20, fill=255)
    img.paste(k, (x, y), maske)
    if platz:
        f = schrift(80, TITEL_SCHRIFT)
        t = f'#{platz}'
        schrift_text(img, (LAYOUT['rechts'] - ImageDraw.Draw(img).textlength(t, font=f) - 24,
                           LAYOUT['mini'][1] + 22), t, f, rand=3)
    return img


def bild_rgb(im):
    """Echte Transparenz sichtbar machen, statt verborgene RGB-Pixel anzuzeigen."""
    if 'A' not in im.getbands() and 'transparency' not in im.info:
        return im.convert('RGB')
    rgba = im.convert('RGBA')
    if rgba.getchannel('A').getextrema()[0] == 255:
        return rgba.convert('RGB')
    raster = Image.new('RGBA', rgba.size, (240, 240, 240, 255))
    d = ImageDraw.Draw(raster)
    block = max(12, min(rgba.size) // 16)
    for y in range(0, rgba.height, block):
        for x in range(0, rgba.width, block):
            if (x // block + y // block) % 2:
                d.rectangle((x, y, x + block - 1, y + block - 1), fill=(210, 210, 210, 255))
    return Image.alpha_composite(raster, rgba).convert('RGB')


def karten_platz(groesse, kasten=None):
    return einpassen(groesse, LAYOUT['gross'] if kasten == 'gross' else LAYOUT['foto'] if kasten else LAYOUT['karte'])


def ecken_maske(groesse, ziel):
    """Abgerundete Ecken der Karte als Graubild - fuer das lebende Bild ueber der Karte."""
    maske = Image.new('L', groesse, 0)
    ImageDraw.Draw(maske).rounded_rectangle((0, 0, *groesse), 28, fill=255)
    maske.save(ziel)
    return ziel


def karten_ebene(karte, kasten=None):
    """Die Karte allein (abgerundet, mit Schatten) auf durchsichtigem Bild."""
    k = bild_rgb(Image.open(karte))
    x, y, w, h = karten_platz(k.size, kasten)
    k = k.resize((w, h), Image.LANCZOS)
    img = Image.new('RGBA', (B, H), (0, 0, 0, 0))
    schatten = Image.new('RGBA', (B, H), (0, 0, 0, 0))
    ImageDraw.Draw(schatten).rounded_rectangle((x, y + 14, x + k.width, y + 14 + k.height), 28,
                                              fill=(0, 0, 0, 170))
    img.alpha_composite(schatten.filter(ImageFilter.GaussianBlur(18)))
    maske = Image.new('L', k.size, 0)
    ImageDraw.Draw(maske).rounded_rectangle((0, 0, *k.size), 28, fill=255)
    img.paste(k, (x, y), maske)
    return img


# 28.10.2026 (TikTok: Abbruch bei 0:01-0:02): Titel in hoechstens 0,35 s statt 0,9 s fertig getippt.
TIPP_S_JE_ZEICHEN, TIPP_HOECHSTENS_S = 0.015, 0.35


def tipp_eingabe(ein, ebene, zeichne, titel, ordner):
    """Titel der ersten Einstellung Buchstabe fuer Buchstabe (Nutzerhinweis 10.10.2026, TikTok-Analyse:
    „Titel mit Typing-Sound - der Zuschauer weiss sofort, worum es geht"). Statt des festen Ebenen-
    Bildes eine kurze Bildfolge; overlay haelt danach das letzte (vollstaendige) Bild."""
    gesamt = titel_zeichen(titel)
    bilder = max(2, min(int(TIPP_HOECHSTENS_S * FPS), int(gesamt * TIPP_S_JE_ZEICHEN * FPS)))
    # GEMESSEN 14.11.2026 (Rockstar-Langvideo zeigte den Tesla-Titel): der Ordner wandert im Teilbau-Cache von
    # Video zu Video; ffmpeg liest tipp_%03d.png bis zur letzten vorhandenen Nummer - alte, laengere Folgen weg.
    for alt in Path(ordner).glob('tipp_*.png'):
        alt.unlink()
    for k in range(bilder):
        zeichne(math.ceil(gesamt * (k + 1) / bilder)).save(Path(ordner) / f'tipp_{k:03d}.png')
    pos = ein.index(str(ebene))
    start = pos - 1
    if ein[max(0, start - 4):start] == ['-loop', '1', '-framerate', str(FPS)]:
        start -= 4
    return ein[:start] + ['-framerate', str(FPS), '-start_number', '0', '-i',
                          str(Path(ordner) / 'tipp_%03d.png')] + ein[pos + 1:]


# Nutzer 06.11.2026 "es fehlen Clips" -> Vorschlag "bewegter Screenshot" freigegeben: wie eine Bildschirmaufnahme
# faehrt die Kamera auf den gelb markierten Absatz (seitenbild.marke) und zoomt um FOKUS_ZOOM heran. Vorher stand
# der Screenshot fast still (+3 %/s mittig, hoechstens 10 %).
FOKUS_ZOOM = 0.25


def fokus_zoom(fx, fy, n, staerke=None):
    """zoompan-Ausdruecke (z, x, y): weiche Fahrt (smoothstep) in n Bildern vom Bildmittelpunkt zum Punkt fx/fy
    (Anteile 0-1 des Bildes), Zoom 1 -> 1+staerke (Standard FOKUS_ZOOM); der Ausschnitt bleibt immer im Bild."""
    staerke = FOKUS_ZOOM if staerke is None else staerke
    e = f'(min(on/{max(1, int(n))},1)*min(on/{max(1, int(n))},1)*(3-2*min(on/{max(1, int(n))},1)))'
    z = f'1+{staerke:.4f}*{e}'
    x = f'max(0,min(iw-iw/zoom,iw*(0.5+({fx:.4f}-0.5)*{e})-iw/zoom/2))'
    y = f'max(0,min(ih-ih/zoom,ih*(0.5+({fy:.4f}-0.5)*{e})-ih/zoom/2))'
    return z, x, y


def fokus_punkt(foto, quelle, kasten):
    """(fx, fy) des markierten Absatzes im fertigen Bild als Anteil von B/H, sonst None."""
    m = (quelle or {}).get('marke') if isinstance(quelle, dict) else None
    if not m or len(m) != 2:
        return None
    with Image.open(foto) as im:
        x, y, w, h = karten_platz(im.size, kasten)
    return (x + w / 2) / B, (y + (m[0] + m[1] / 2) * h) / H


# Nutzer 16.11.2026: "noch weiter ran zoomen bis es voll Bild wird ... weil die Fotos immer noch klein bleiben",
# fuer beide Kanaele und Langvideos. Die Karte (Short 787x1400 von 1080x1920, lang 1536x864 von 1920x1080) zoomte
# nur bis ZOOM_KARTE_MAX 110 %. Jetzt faehrt sie weich auf sich selbst, bis sie das ganze Bild deckt (Short ~137 %,
# lang 125 %), und haelt dort. Probe 16.11. (business-market.png) vom Nutzer angefordert.
VOLLBILD_ANTEIL = 0.75  # nach diesem Anteil der Einstellung ist das Vollbild erreicht
VOLLBILD_RAND = 1.04    # Eckenradius 28 px der Karte liegt sonst in den Bildecken (dunkle Zwickel)


def vollbild_fokus(bild, kasten, dauer):
    """fokus fuer karten_filter: (fx, fy, n, staerke) - Fahrt auf die Kartenmitte, Zoom bis die Karte B x H deckt."""
    with Image.open(bild) as im:
        x, y, w, h = karten_platz(im.size, kasten)
    voll = max(B / w, H / h) * VOLLBILD_RAND  # etwas weiter: die abgerundeten Kartenecken verschwinden
    return (x + w / 2) / B, (y + h / 2) / H, max(1, int(dauer * FPS * VOLLBILD_ANTEIL)), voll - 1


DREH_MIN_S = 1.5


def drehclips(shots, kanal, zahl_slots=()):
    """Einstellungen, in denen sich ein 3D-Motiv dreht. Nutzer 12.11.2026: "nicht immer alles drehen, sondern das,
    was Sinn macht" und dann "keine konkrete Zahl von Drehungen, sondern bei allen Motiven, wo es wirklich passt":
    keine Hoechstzahl; es dreht sich jedes vom Planer gewaehlte 3D-Motiv mit Clip, ausser die Einstellung ist
    kuerzer als DREH_MIN_S (hektisch), eine Zahl liegt darueber (Schrift wackelt) oder dasselbe Motiv drehte sich
    in diesem Video schon (dieselbe Bewegung zweimal wirkt wie eine Wiederholung). Sonst steht das Motiv."""
    import bibliothek
    aus, gesehen = set(), set()
    for i, shot in enumerate(shots):
        t = shot.get('teil') or {}
        asset = t.get('asset')
        if t.get('bildmodus') != 'asset' or i in zahl_slots or asset in gesehen \
                or shot.get('dauer_s', 0) < DREH_MIN_S or not bibliothek.clip(asset, kanal):
            continue
        aus.add(i)
        gesehen.add(asset)
    return aus


def karten_filter(hg, ebene, kpfad, zoom=False, lebend=None, fokus=None):
    """ffmpeg-Eingaben und Filter fuer einen Karten-Abschnitt: Hintergrund
    abgedunkelt und weich, Karte gleitet in 0,35 s von unten herein und blendet
    auf (sichtbarer Wechsel je Platz), Schrift obenauf.

    GEMELDET 18.10.2026 (Nutzer): „bei den aktuellen Videos gibt's kein Zoom-in mehr beim Motiv".
    Seit 90c35fa (10.10.) zeigte der Short jedes Motiv als Karte; der Zoom-Zweig war unerreichbar,
    das Motiv stand bis auf den 0,35-s-Einflug still. zoom=True: langsamer Zoom auf Motiv und
    Hintergrund (Schrift bleibt ruhig), ~1,2 %/s, hoechstens ZOOM_KARTE_MAX."""
    ist_bild = Path(hg).suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp')
    if not Path(hg).suffix:  # heruntergeladene Demo-Bilder haben teils keinen Dateisuffix
        try:
            with Image.open(hg) as im:
                im.verify()
            ist_bild = True
        except (OSError, ValueError):
            pass
    hg_ein = (['-loop', '1', '-framerate', str(FPS), '-i', str(hg)] if ist_bild
              else ['-stream_loop', '-1', '-i', str(hg)])
    filt = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,fps={FPS},'
            f'eq=brightness=-0.12:saturation=0.95,gblur=sigma=18[bg];'
            f'[2:v]format=rgba,fade=in:st=0:d=0.35:alpha=1[k];'
            f"[bg][k]overlay=x=0:y='32*max(0,1-t/0.35)':eval=frame[b1];")
    if lebend:
        # Nutzer 28.10.2026 "lebende Bilder": die Parallax-Fahrt (parallax.py) liegt deckungsgleich ueber
        # der stehenden Karte - Schatten, Ecken und Einflug bleiben wie bisher.
        video, maske, (x, y, w, h) = lebend
        filt = filt.replace('[b1];', '[b0];') + (
            f'[3:v]scale={w}:{h},fps={FPS},format=rgba[lv];[4:v]format=gray,scale={w}:{h}[lm];'
            f'[lv][lm]alphamerge,fade=in:st=0:d=0.35:alpha=1[lk];'
            f"[b0][lk]overlay=x={x}:y='{y}+32*max(0,1-t/0.35)':eval=frame[b1];")
    if zoom and fokus:
        z, x, y = fokus_zoom(*fokus)
        filt += (f"[b1]scale={2 * B}:{2 * H},zoompan=z='{z}':x='{x}':y='{y}'"
                 f':d=1:s={B}x{H}:fps={FPS}[b2];[b2][1:v]overlay=0:0,format=yuv420p')
    else:
        filt += (f"[b1]zoompan=z='{ZOOM_KARTE}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                 f':d=1:s={B}x{H}:fps={FPS}[b2];[b2][1:v]overlay=0:0,format=yuv420p' if zoom else
                 f'[b1][1:v]overlay=0:0,format=yuv420p')
    if kpfad is None:  # Abschnitt ohne Karte: nur Hintergrund + Schrift
        return [*hg_ein, '-loop', '1', '-framerate', str(FPS), '-i', str(ebene)], filt.split('[2:v]')[0] +             '[bg][1:v]overlay=0:0,format=yuv420p'
    return [*hg_ein, '-loop', '1', '-framerate', str(FPS), '-i', str(ebene),
            '-loop', '1', '-framerate', str(FPS), '-i', str(kpfad)] + (
        ['-i', str(lebend[0]), '-loop', '1', '-framerate', str(FPS), '-i', str(lebend[1])] if lebend else []), filt


def hintergrund_holen(s, schon, dauer, quellen, aus):
    """Einmal je Video: bewegter, ruhiger Hintergrund (Kanal-Suchbegriff), den
    die KI aus den Pixabay-Vorschaubildern waehlt. Rueckfall: Farbverlauf."""
    suche = s.get('hintergrund_suche') or 'abstract technology background'
    clip, q = clip_fuer(suche, schon, dauer, f'calm, slow, dark {suche}, no text, no people, no logos')
    if clip:
        quellen.append(q)
        return clip
    pfad = aus / 'verlauf.png'
    verlauf_bild(akzent_farbe(s)).save(pfad)
    return pfad


def verlauf_bild(akzent):
    """Rueckfall-Hintergrund: dunkel in der Kanalfarbe. GEMESSEN: weisse
    GitHub-Karten unscharf als Hintergrund ergaben ein mattes Grau."""
    v = np.linspace(0, 1, H)[:, None, None]
    oben, unten = np.array(akzent) * 0.28, np.array((4, 6, 14))
    return Image.fromarray(np.repeat((oben * (1 - v) + unten * v).astype(np.uint8), B, axis=1))


FORTSCHRITT = {'plaetze': [], 'aktuell': None}  # in main() je Abschnitt gesetzt


def fortschritt_zeichnen(img, akzent):
    """GEMESSEN 04.10.2026 (Vorbild sprich.ai): eine Leiste oben zeigt, wo man in
    der Liste steht - der Zuschauer sieht, dass noch etwas kommt, und bleibt."""
    plaetze, akt = FORTSCHRITT['plaetze'], FORTSCHRITT['aktuell']
    if len(plaetze) < 3:
        return
    d = ImageDraw.Draw(img)
    y, breite = LAYOUT['progress_y'], min(700, 110 * (len(plaetze) - 1))
    xs = [LAYOUT['mitte'] - breite / 2 + breite * k / (len(plaetze) - 1) for k in range(len(plaetze))]
    grau = (110, 120, 135, 255)
    d.line((xs[0], y, xs[-1], y), fill=grau, width=5)
    if akt in plaetze:
        d.line((xs[0], y, xs[plaetze.index(akt)], y), fill=akzent + (255,), width=7)
    for x, p in zip(xs, plaetze):
        if p == akt:
            r = 24
            d.ellipse((x - r, y - r, x + r, y + r), fill=akzent + (255,), outline=(255, 255, 255, 255), width=4)
            f = schrift(30, TITEL_SCHRIFT)
            d.text((x - d.textlength(str(p), font=f) / 2, y - 19), str(p), font=f, fill=(8, 16, 24, 255))
        elif akt is not None and p > akt:  # schon gezeigt (Countdown)
            d.ellipse((x - 11, y - 11, x + 11, y + 11), fill=akzent + (255,))
        else:
            d.ellipse((x - 11, y - 11, x + 11, y + 11), fill=(20, 26, 36, 255), outline=grau, width=4)


def werkzeug_kopf(img, werkzeug, nr, akzent, logo=None):
    """GEMELDET 10.10.2026 (AI Tools): Tool-Name gross oben, solange es um dieses Tool geht;
    am Anfang jedes Tool-Abschnitts zusaetzlich sein echtes Logo."""
    if nr == 0:
        return  # Bild 0 traegt oben den Videotitel; Name/Logo dort verdeckten die Figur (Vorschau 10.10.)
    d = ImageDraw.Draw(img)
    y = LAYOUT['titel_y']
    tafel = None
    if logo is not None:
        # GEMESSEN 29.10.2026: die grosse Logo-Tafel unter dem Namen lag mitten auf dem Bild - auf der Zahl
        # "9,000" (Rolls-Royce) und auf dem Text des MCP-Screenshots (KI 40917784096). Jetzt ein kleines
        # Abzeichen links neben dem Namen in der Kopfzeile; es beruehrt das Bild nie.
        hoehe = 96 if B < H else 80
        l = logo.copy()
        l.thumbnail((hoehe * 3, hoehe - 20), Image.LANCZOS)
        tafel = Image.new('RGBA', (l.width + 20, hoehe), (0, 0, 0, 0))
        ImageDraw.Draw(tafel).rounded_rectangle((0, 0, tafel.width - 1, tafel.height - 1), 18,
                                                fill=(255, 255, 255, 240), outline=akzent + (255,), width=4)
        tafel.alpha_composite(l, (10, (hoehe - l.height) // 2))
    # GEMESSEN 04./05.11.2026 (Business, 8 Baufehler, u. a. 42010782370): langer Firmenname plus Logo passte
    # nicht in die Kopfzeile -> ValueError, ganzer Bau abgebrochen. Die Kopfzeile ist Beiwerk: erst ohne Logo,
    # dann ohne Rechtsform-Zusatz, sonst ohne Kopfzeile weiterbauen.
    kurz = re.sub(r'\s*\(.*?\)|,?\s+(?:co\.?,?\s*)?(?:inc|ltd|llc|plc|corp(?:oration)?|company|'
                  r'gmbh|ag|s\.?a|n\.?v|k\.?k)\.?$', '', werkzeug, flags=re.I).strip() or werkzeug
    f = None
    for name, t in ((werkzeug, tafel), (werkzeug, None), (kurz, None)):
        platz = (t.width + 24) if t else 0
        try:
            f = text_font(name.upper(), 76 if B < H else 64,
                          breite=LAYOUT['rechts'] - LAYOUT['links'] - 32 - platz)
        except ValueError:
            continue
        werkzeug, tafel = name, t
        break
    if f is None:
        print(f'Kopfzeile ausgelassen: Name zu lang ({werkzeug[:40]})', flush=True)
        return
    gesamt = platz + d.textlength(werkzeug.upper(), font=f)
    links = B / 2 - gesamt / 2
    if tafel:
        img.alpha_composite(tafel, (int(links), int(y + f.size / 2 - tafel.height / 2 + 8)))
    schrift_text(img, (links + platz, y), werkzeug.upper(), f, akzent, rand=4)


def bild_fuer(teil, titel, nr, gesamt, durchsichtig=False, karte=None, akzent=(32, 210, 190), logo=None,
              titel_bis=None):
    """Ebene je Abschnitt: Titel, Platz, Name.
    durchsichtig=True: nur Schrift + sanfte Abdunklung, als Ebene ueber einem
    Videoclip. karte: Vorschaubild der Quelle, gross in der Mitte."""
    if karte:
        # Nur Schrift - Hintergrund (bewegter Clip) und Karte (fliegt ein)
        # setzt ffmpeg darunter bzw. dazu. GEMELDET: „wirkt wie eine Diashow".
        img = Image.new('RGBA', (B, H), (0, 0, 0, 0))
        # Name gross unter der Platznummer - auf Hugging-Face-Karten ist er winzig.
        # GEMESSEN: unter der Karte klebte er an den Untertiteln (gelb ueber weiss).
        if teil.get('name'):
            fn = text_font(teil['name'], 52)
            nb = ImageDraw.Draw(img).textlength(teil['name'], font=fn)
            schrift_text(img, (LAYOUT['mitte'] - nb / 2, LAYOUT['name_y']), teil['name'], fn, akzent)
    elif durchsichtig:
        img = Image.new('RGBA', (B, H), (0, 0, 0, 0))
        schatten = np.zeros((H, B, 4), dtype=np.uint8)
        a = np.zeros(H)
        oben = min(H, LAYOUT['foto'][1] + 60)
        unten = LAYOUT['foto'][3]
        a[:oben] = np.linspace(160, 0, oben)
        a[unten:] = np.linspace(0, 150, H - unten)
        schatten[..., 3] = a[:, None].astype(np.uint8)
        img = Image.alpha_composite(img, Image.fromarray(schatten, 'RGBA'))
    else:
        img = hintergrund(nr)
    if nr == 0 or teil.get('platz'):
        titel_zeichnen(img, titel, akzent, titel_bis)
    fortschritt_zeichnen(img, akzent)
    d = ImageDraw.Draw(img)
    if teil.get('platz'):
        f = schrift(110, TITEL_SCHRIFT)
        t = f"#{teil['platz']}"
        schrift_text(img, (LAYOUT['mitte'] - d.textlength(t, font=f) / 2,
                           LAYOUT['platz_y']), t, f, rand=3)
    # GEMELDET 04.10.2026 (Flop-Video Skydance): Bei einer Geschichte schrieb die KI
    # „Part 1 ... Part 7" ins Namensfeld - eingeblendet wirkte das verwirrend.
    # Namen gehoeren nur zu Ranglisten-Plaetzen.
    if teil.get('name') and (teil.get('platz') or B > H) and not karte:
        f = text_font(teil['name'], 52 if teil.get('platz') else 42)
        y = LAYOUT['name_y'] if teil.get('platz') else 150
        schrift_text(img, (LAYOUT['mitte'] - d.textlength(teil['name'], font=f) / 2,
                           y), teil['name'], f, akzent)
    if str(teil.get('werkzeug') or '').strip() and not teil.get('platz'):
        werkzeug_kopf(img, str(teil['werkzeug']).strip()[:40], nr, akzent, logo)
    return img


PIXABAY_CACHE = Path('clips')
REGELN = []  # gelernte Regeln des Kanals (lernen.py), in main() gesetzt
# Stuecke, die eine Urheberrechts-Meldung ausgeloest haben - nie wieder nehmen
MUSIK_SPERRE = Path(__file__).resolve().parent.parent / 'musik_gesperrt.json'


def regel_text():
    return ('\nRules learned from earlier quality reviews: ' + ' | '.join(REGELN)) if REGELN else ''
# Eigene, ehrliche Kennung. GEMESSEN: Pixabays Schutzdienst blockt die
# Standard-Kennung „Python-urllib" (HTTP 403, Fehler 1010); mit Kennung: 200.
KENNUNG = {'User-Agent': 'Contentfabrik/1.0 (https://github.com/aKhaaaaaan/contentfabrik; privates Video-Tool)'}
# GEMESSEN 21.10.2026: Wikimedia (Wikipedia-API, Commons) beantwortet jede Anfrage mit HTTP 429, wenn die
# Kennung keine vollstaendige Kontaktadresse (https://...) enthaelt - Business-Skripte hatten "0 Quellen",
# Story/Fakten fielen durch (Boeing, United, Lego). Richtlinie: meta.wikimedia.org/wiki/User-Agent_policy
WIKI_KENNUNG = {'User-Agent': 'Contentfabrik/1.0 (https://github.com/aKhaaaaaan/contentfabrik; private video tool)'}


# GEMESSEN 02.10.2026: Ein reiner Greenscreen-Clip landete als Hintergrund
# hinter „#2 LTX 2.5" - Rohmaterial zum Freistellen, nie als Bild brauchbar.
UNBRAUCHBAR = re.compile(r'green ?screen|chroma|blue ?screen', re.I)


def waehle(kandidaten, satz):
    """Die KI sieht die Vorschaubilder und nimmt das, was zum gesprochenen Satz
    passt. Passt keins oder faellt die Auswahl aus: [] statt beliebigem Material."""
    import urllib.request
    if not kandidaten or not satz or not os.environ.get('GEMINI_API_KEY'):
        return []
    try:
        bilder = [urllib.request.urlopen(urllib.request.Request(
            next(v['thumbnail'] for art in ('large', 'medium', 'small', 'tiny')
                 if (v := h['videos'].get(art, {})).get('thumbnail')), headers=KENNUNG), timeout=20).read()
                  for h in kandidaten]
        from skript import gemini, SEHEN
        # GEMESSEN 30.10.2026 (KI 41093721999): alle 3 Pixabay-Clips fielen beim Schlusspruefer mit 2/10 durch
        # (Kerzen zu "wie ein Kollege", Audiogeraete, Tippen zu "Bezahlplaene") - die Auswahl nahm den besten von
        # sechs, auch wenn keiner passte. Wie bei Archivclips (archivclip.MIN_NOTE) erst ab 7/10.
        wahl, _ = gemini(
            prompts.auswahl('stock', satz, len(bilder),
                            [{'index': i, 'tags': h.get('tags', '')} for i, h in enumerate(kandidaten)],
                            regel_text(), 'lang' if B > H else 'short')
            # GEMESSEN 30.10.2026 (Kongo Gumi 41103117263): ein Toepfer-Clip kam fuer "sons and sons-in-law" durch,
            # der Schlusspruefer gab 2/10. Gleicher Massstab wie dort: erst beschreiben (gesehen), dann benoten.
            + '\nFIRST describe in gesehen only what the chosen frame visibly shows, ignoring tags. THEN give note '
              '(1-10): how directly that visible subject and action show what these exact words say; 7 means a '
              'viewer sees the connection at once. A merely related object, place or craft, a generic worker or '
              'generic mood footage is at most 4. ' + prompts.ABSTRAKTE_EREIGNISSE,
            {'type': 'OBJECT', 'properties': {'gesehen': {'type': 'STRING'}, 'nummer': {'type': 'INTEGER'},
                                              'note': {'type': 'INTEGER'}},
             'required': ['gesehen', 'nummer', 'note']},
            # GEMESSEN: mit dem grossen Modell ~60 s je Abschnitt (384 s je Video)
            temperatur=0.1, bilder=bilder, modelle=SEHEN)
        n, note = wahl['nummer'], wahl.get('note')
        if type(n) is int and 0 <= n < len(kandidaten) and not (type(note) is int and note >= CLIP_NOTE_MIN):
            print(f'Clip-Auswahl: bester Stockclip nur {note}/10 - anderes Bildmaterial')
            return []
        return [kandidaten[n]] if type(n) is int and 0 <= n < len(kandidaten) else []
    except Exception as e:
        print('Clip-Auswahl ausgefallen - anderes Bildmaterial verwenden:', type(e).__name__)
        return []


def kurz_zahl(n):
    return f'{n / 1e6:.1f}M' if n >= 1e6 else f'{n / 1e3:.1f}K' if n >= 1e3 else str(n)


def hf_karte(modell, ziel):
    """Eigene Karte aus den offiziellen Hugging-Face-Daten. GEMESSEN: Deren
    Vorschaubilder sind alle derselbe blau-orange Verlauf mit winzigem Namen -
    jeder Platz sah gleich aus. Jetzt: Name gross, Aufgabe, Likes, Downloads."""
    import urllib.request
    d = json.load(urllib.request.urlopen(urllib.request.Request(
        f'https://huggingface.co/api/models/{modell}', headers=KENNUNG), timeout=20))
    W, Hk = 1200, 640
    v = np.linspace(0, 1, W)[None, :, None]
    img = Image.fromarray(np.repeat((np.array((22, 30, 52)) * (1 - v) + np.array((10, 14, 28)) * v)
                                    .astype(np.uint8), Hk, axis=0))
    dr = ImageDraw.Draw(img)
    grau, akzent = (150, 160, 180), (32, 210, 190)
    dr.text((64, 56), d.get('author') or modell.split('/')[0], font=schrift(44), fill=grau)
    name = modell.split('/')[-1]
    groesse = 104
    while dr.textlength(name, font=schrift(groesse, TITEL_SCHRIFT)) > W - 128 and groesse > 48:
        groesse -= 4
    dr.text((64, 116), name, font=schrift(groesse, TITEL_SCHRIFT), fill=(255, 255, 255))
    aufgabe = (d.get('pipeline_tag') or '').replace('-to-', ' to ').replace('-', ' ').upper()
    if aufgabe:
        f = schrift(38)
        b = dr.textlength(aufgabe, font=f)
        dr.rounded_rectangle((64, 270, 64 + b + 48, 336), 33, fill=akzent)
        dr.text((88, 280), aufgabe, font=f, fill=(8, 16, 24))
    # GEFUNDEN von der KI-Pruefung: „0 Downloads" bei einem neuen Modell (zaehlt
    # nur 30 Tage) wirkt wie ein Fehler - eine 0 wird nicht gezeigt.
    werte = [(w, z) for w, z in (('LIKES', d.get('likes', 0)), ('DOWNLOADS', d.get('downloads', 0))) if z]
    for x, (wort, zahl) in zip((64, 520), werte):
        dr.text((x, 392), kurz_zahl(zahl), font=schrift(96, TITEL_SCHRIFT), fill=(255, 214, 10))
        dr.text((x + 4, 504), wort, font=schrift(34), fill=grau)
    f = schrift(32)
    dr.text((W - 64 - dr.textlength('huggingface.co', font=f), Hk - 72), 'huggingface.co', font=f, fill=grau)
    img.save(ziel)
    return ziel


def karte_fuer(url):
    """Offizielles Vorschaubild der Quelle (GitHub/Hugging Face) - zeigt genau
    das genannte Werkzeug mit Name, Beschreibung, Sternen. Die Plattformen
    stellen diese Bilder zum Teilen bereit."""
    import urllib.request, hashlib
    m = re.match(r'https?://(github\.com|huggingface\.co)/([\w.-]+/[\w.-]+)', url or '')
    if not m:
        return None
    adresse = (f'https://opengraph.githubassets.com/1/{m[2]}' if m[1] == 'github.com' else
               f'https://cdn-thumbnails.huggingface.co/social-thumbnails/models/{m[2]}.png')
    PIXABAY_CACHE.mkdir(exist_ok=True)
    ziel = PIXABAY_CACHE / f"karte_{hashlib.sha1(adresse.encode()).hexdigest()[:12]}.png"
    if m[1] == 'huggingface.co':
        try:  # Zahlen sind tagesaktuell - darum je Lauf neu zeichnen, nicht zwischenspeichern
            return hf_karte(m[2], PIXABAY_CACHE / f"karte_hf_{hashlib.sha1(m[2].encode()).hexdigest()[:12]}.png")
        except Exception as e:
            print('Eigene HF-Karte nicht moeglich, nehme Vorschaubild:', str(e)[:100])
    try:
        if not ziel.exists():
            ziel.write_bytes(urllib.request.urlopen(urllib.request.Request(adresse, headers=KENNUNG), timeout=30).read())
        Image.open(ziel).verify()
        return ziel
    except Exception as e:
        print('Vorschaubild fehlt:', adresse, str(e)[:100])
        return None


def readme_medien(url):
    """[(bild_url, alt_text)] aus der README einer GitHub-/Hugging-Face-Seite; None ohne README.
    Logos, Abzeichen, SVG und Sternediagramme fallen weg (zeigen nicht, WAS das Werkzeug macht)."""
    import urllib.request, urllib.parse
    m = re.match(r'https?://(github\.com|huggingface\.co)/([\w.-]+/[\w.-]+)', url or '')
    if not m:
        return None
    roh, basis = ((f'https://huggingface.co/{m[2]}/raw/main/README.md', f'https://huggingface.co/{m[2]}/resolve/main/')
                  if m[1] == 'huggingface.co' else
                  (f'https://raw.githubusercontent.com/{m[2]}/HEAD/README.md',
                   f'https://raw.githubusercontent.com/{m[2]}/HEAD/'))
    try:
        text = urllib.request.urlopen(urllib.request.Request(roh, headers=KENNUNG), timeout=20).read().decode(
            'utf-8', 'replace')
    except Exception as e:
        print('Keine Beschreibung fuer Beispielbilder:', m[2], str(e)[:80])
        return None
    links = [(l, a) for a, l in re.findall(r'!\[([^\]]*)\]\(\s*([^)\s]+)', text)]
    links += [(l, '') for l in re.findall(r'<img[^>]+src=["\']([^"\']+)', text, re.I)]
    aus = []
    for l, a in links:
        l = urllib.parse.urljoin(basis, l.replace('/blob/', '/raw/'))
        # 15.10.2026 (Lauf 38723213588): Werbebanner zeigt keine Funktion ("promotional branding slide").
        if re.search(r'shields\.io|badge|banner|logo|icon|avatar|\.svg(\?|$)|license|star-history|discord|twitter',
                     l, re.I) or l in [x for x, _ in aus]:
            continue
        aus.append((l, a.strip()[:200]))
    return aus


def gif_bilder(ziel, anzahl=4):
    """Animierte Vorfuehrung (README-GIF) -> bis zu `anzahl` gleichmaessig verteilte Standbilder.
    GEMELDET 09.10.2026 (Aurelio, Nutzernote 6/10): das demo.gif zeigte genau Vermoegen,
    Fonds-Durchblick und Chat - genutzt wurde kein einziges Bild davon."""
    try:
        with Image.open(ziel) as im:
            n = getattr(im, 'n_frames', 1)
            if n < 2:
                return []
            aus = []
            for k in range(anzahl):
                im.seek(min(n - 1, int((k + .5) * n / anzahl)))
                f = ziel.with_name(f'{ziel.name}_bild{k}.jpg')
                if not f.exists():
                    bild_rgb(im).save(f, 'JPEG', quality=92)
                aus.append(f)
            return aus
    except Exception:
        return []


def _inhalt(kanten, achse):
    """Anteil der Kantenpixel je Spalte (achse=0) bzw. Zeile (achse=1)."""
    w, h = kanten.size
    px = kanten.load()
    if achse == 0:
        return [sum(1 for y in range(h) if px[x, y]) / h for x in range(w)]
    return [sum(1 for x in range(w) if px[x, y]) / w for y in range(h)]


def _bloecke(werte, luecke, schwelle=0.01):
    """Zusammenhaengende Bereiche mit Inhalt; Luecken bis `luecke` werden ueberbrueckt."""
    aus, start, ende, leer = [], None, 0, 0
    for i, v in enumerate(list(werte) + [0] * (luecke + 1)):
        if v > schwelle:
            start = i if start is None else start
            ende, leer = i + 1, 0
        elif start is not None:
            leer += 1
            if leer > luecke:
                aus.append((start, ende))
                start, leer = None, 0
    return aus


def bildbereiche(im):
    """Inhaltsbereiche eines breiten Screenshots als (x0, y0, x1, y1), links nach rechts.

    GEMESSEN 17.10.2026 (KI Talorys, Lauf 39017190861): Das starre Drittel zeigte links nur die
    Menueleiste ("App-Menue ohne Bezug", 2-5/10) und rechts eine leere dunkle Flaeche ("Bild ist
    leer und dunkel", 1/10), obwohl die Originale genau Erinnerungen/Aufgaben/Zeitplaene zeigen.
    Jetzt: Spalten mit Kanten finden, schmale Leisten (< 20 % Breite) und leere Flaechen weglassen,
    breite Inhaltsbloecke weiter in hochformattaugliche Stuecke teilen, Stuecke ohne Inhalt verwerfen.
    """
    from PIL import ImageFilter
    w, h = im.size
    klein = im.convert('L').resize((480, max(1, round(480 * h / w))))
    kanten = klein.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > 24 else 0)
    f = w / 480
    stuecke = []
    spalten = _inhalt(kanten, 0)
    for a, b in _bloecke(spalten, 480 // 25):
        if (b - a) < 0.2 * 480:
            continue  # Menueleiste, Rand, einzelnes Symbol
        zeilen = _bloecke(_inhalt(kanten.crop((a, 0, b, kanten.height)), 1), kanten.height // 10)
        oben, unten = (zeilen[0][0], zeilen[-1][1]) if zeilen else (0, kanten.height)
        x0, x1, y0, y1 = round(a * f), round(b * f), round(oben * f), round(unten * f)
        y0, y1 = max(0, y0 - 8), min(h, y1 + 8)
        verh = (x1 - x0) / max(1, y1 - y0)
        n = 3 if verh >= 1.8 else 2 if verh >= 1.3 else 1
        # Schnitt in die leerste Spalte nahe der Teilungsstelle legen - nicht mitten durch eine Textzeile
        # (Talorys-Chat: "Added the task 'prep" | "are slides for Monday").
        rand = max(1, (b - a) * 15 // 100)
        schnitte = [a]
        for k in range(1, n):
            ideal = a + (b - a) * k // n
            fenster = range(max(schnitte[-1] + 1, ideal - rand), min(b - 1, ideal + rand) + 1)
            schnitte.append(min(fenster, key=lambda x: (spalten[x], abs(x - ideal)), default=ideal))
        schnitte.append(b)
        stuecke += [(round(s * f), y0, round(e * f), y1) for s, e in zip(schnitte, schnitte[1:])]
    dichte = []
    for x0, y0, x1, y1 in stuecke:
        t = kanten.crop((round(x0 / f), round(y0 / f), max(round(x0 / f) + 1, round(x1 / f)),
                         max(round(y0 / f) + 1, round(y1 / f))))
        dichte.append(sum(1 for v in t.getdata() if v) / max(1, t.width * t.height))
    beste = max(dichte, default=0)
    return [s for s, d in zip(stuecke, dichte) if d >= max(0.004, 0.3 * beste)][:3]


def bildteile(ziel):
    """Breiten Screenshot in getrennte, nicht ueberlappende Inhaltsbereiche teilen (hoechstens drei).

    Nutzerentscheidung 15.10.2026: KI-Werkzeuge haben meist nur 2-6 README-Screenshots, das Video
    braucht 18 Motive. Lauf 38703468700 fuellte die Luecke mit gemalten Laptop-Szenen (Pruefer
    2/10). Jeder Bereich zeigt einen anderen Teil der echten Oberflaeche und passt ins Hochformat;
    nie dieselbe Stelle zweimal. Hochformat/kleine Bilder bleiben ganz. Bereiche siehe bildbereiche();
    neue Dateinamen, damit alte Drittel aus dem Clip-Cache nicht weiterverwendet werden.
    """
    try:
        with Image.open(ziel) as im:
            if getattr(im, 'n_frames', 1) > 1:
                return []
            w, h = im.size
            if w < 1.3 * h or w // 3 < 300 or h < 270:
                return []
            bereiche = bildbereiche(im)
            if not bereiche:
                return []
            rgb = bild_rgb(im)
            aus = []
            for k, kasten in enumerate(bereiche):
                f = Path(ziel).with_name(f'{Path(ziel).name}_bereich{k}.jpg')
                if not f.exists():
                    rgb.crop(kasten).save(f, 'JPEG', quality=92)
                aus.append(f)
            return aus
    except Exception:
        return []


def dateiname_treffer(pfade, satz):
    """Erster freier Kandidat, dessen README-Dateiname ein Wort des Satzes nennt (ohne KI-Anfrage)."""
    worte = {w for w in re.findall(r'[a-z]{4,}', satz.split(' Visual:')[0].lower())}
    for ziel, l in pfade:
        name = l.split('#')[0].rsplit('/', 1)[-1].rsplit('.', 1)[0]
        teile = {t.lower() for t in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])', name) if len(t) >= 4}
        if teile & worte:
            return ziel, l
    return None


def demo_fuer(url, satz='', benutzt=None, gewollt=None):
    """Echtes Anwendungsbeispiel von der Modellseite statt Symbol-Clip.
    GEMELDET (KI-Analyse 04.10.2026): „Keine echten Anwendungsbeispiele - nur
    Grafiken, das gleiche Template 7-mal." Pixabay zeigt nie das echte Modell.
    Die Beschreibung (README) auf Hugging Face/GitHub enthaelt meist Beispiel-
    bilder (Ergebnisse, Oberflaeche). Die KI waehlt das, das zeigt, WAS das
    Werkzeug macht - keine Logos, Abzeichen oder Benchmark-Tabellen.
    Gibt (pfad, quelle) oder (None, None) zurueck."""
    import urllib.request, urllib.parse, hashlib
    m = re.match(r'https?://(github\.com|huggingface\.co)/([\w.-]+/[\w.-]+)', url or '')
    if not m:
        return None, None
    medien = readme_medien(url)
    if medien is None:
        return None, None
    kandidaten = [l for l, _ in medien]
    kandidaten = [l for l in kandidaten if l not in (benutzt or set())]
    if m[2] == 'Qwen/Qwen-Image-2.1':
        kandidaten = [l for l in kandidaten if not l.endswith(('example-01.png', 'example-43.png'))]
    if gewollt:
        kandidaten = [l for l in kandidaten if l == gewollt.split('#')[0]]
    bilder, pfade = [], []
    PIXABAY_CACHE.mkdir(exist_ok=True)
    eintraege = []
    for l in kandidaten[:8]:
        ziel = PIXABAY_CACHE / f"demo_{hashlib.sha1(l.encode()).hexdigest()[:12]}"
        try:
            if not ziel.exists():
                ziel.write_bytes(urllib.request.urlopen(urllib.request.Request(l, headers=KENNUNG), timeout=30).read())
        except Exception:
            continue
        frames = gif_bilder(ziel)
        # Jedes GIF-Standbild ist ein eigener Kandidat (eigene Kennung '#bildN'), damit
        # dieselbe Vorfuehrung mehrere verschiedene Einstellungen liefern kann.
        teile = [] if frames else bildteile(ziel)
        eintraege += ([(f, f'{l}#bild{k}') for k, f in enumerate(frames)
                       if f'{l}#bild{k}' not in (benutzt or set())] if frames else
                      [(f, f'{l}#bereich{k}') for k, f in enumerate(teile)
                       if f'{l}#bereich{k}' not in (benutzt or set())] if teile else [(ziel, l)])
    if gewollt:
        eintraege = [e for e in eintraege if e[1] == gewollt]
    for ziel, l in eintraege:
        try:
            with Image.open(ziel) as im:
                if (im.width < 480 and '#bereich' not in l) or im.height < 270:  # Vorschau-Schnipsel, Symbole
                    continue
                vorschau = bild_rgb(im)
                if ('A' in im.getbands() or 'transparency' in im.info):
                    sichtbar = ziel.with_name(ziel.name + '_sichtbar.jpg')
                    vorschau.save(sichtbar, 'JPEG', quality=95)
                    ziel = sichtbar
                vorschau.thumbnail((512, 512))
                import io
                puffer = io.BytesIO(); vorschau.save(puffer, 'JPEG', quality=80)
            bilder.append(puffer.getvalue()); pfade.append((ziel, l))
        except Exception:
            continue
    if not pfade:
        return None, None
    if gewollt:
        ziel, l = pfade[0]
        print('Beispielbild (redaktionelle Regie):', m[2], l[:90])
        return ziel, {'quelle': 'Beispielbild', 'seite': url, 'datei': l}
    treffer = dateiname_treffer(pfade, satz)
    if treffer:
        # GEMESSEN 15.10.2026: Die Auswahl kostete je Demo-Einstellung eine Gemini-Bildanfrage (27 im
        # Fincept-Lauf) - ein Grund fuer das erschoepfte Tageskontingent. Nennt der Satz den Dateinamen
        # (z.B. "portfolio" -> Portfolio.png), ist die Zuordnung eindeutig; Gemini nur fuer den Rest.
        ziel, l = treffer
        print('Beispielbild (Dateiname passt zum Satz):', m[2], l[:90])
        return ziel, {'quelle': 'Beispielbild', 'seite': url, 'datei': l}
    # Sparsam: Die Wahl je Modellseite wird gespeichert - dasselbe Modell kommt
    # an mehreren Tagen vor, die KI muss nicht jedes Mal neu schauen.
    import hashlib as _h
    merk_key = json.dumps([prompts.VERSION, m[2], satz, [l for _, l in pfade],
                          'lang' if B > H else 'short'], ensure_ascii=False)
    merk = PIXABAY_CACHE / f"demo_wahl_{_h.sha1(merk_key.encode()).hexdigest()[:12]}.json"
    if merk.exists():
        alt = json.loads(merk.read_text(encoding='utf-8'))
        treffer = [(z, l) for z, l in pfade if l == alt.get('datei')]
        if treffer:
            return treffer[0][0], {'quelle': 'Beispielbild', 'seite': url, 'datei': alt['datei']}
        if alt.get('datei') is None:
            return None, None
    try:
        from skript import gemini, SEHEN
        wahl, _ = gemini(
            prompts.auswahl('demo', satz, len(bilder), [{'tool': m[2], 'source_url': url}],
                           regel_text(), 'lang' if B > H else 'short'),
            {'type': 'OBJECT', 'properties': {'nummer': {'type': 'INTEGER'}}, 'required': ['nummer']},
            temperatur=0.1, bilder=bilder, modelle=SEHEN)
        n = wahl['nummer']
    except Exception as e:
        print('Beispielbild-Auswahl ohne KI nicht moeglich:', str(e)[:120])
        return None, None
    if type(n) is not int or not 0 <= n < len(pfade):
        print('Kein brauchbares Beispielbild:', m[2])
        merk.write_text(json.dumps({'datei': None}), encoding='utf-8')
        return None, None
    ziel, l = pfade[n]
    merk.write_text(json.dumps({'datei': l}), encoding='utf-8')
    print('Beispielbild:', m[2], l[:90])
    # Bilder der Modellseite stehen unter der Lizenz des Projekts - Quelle nennen
    return ziel, {'quelle': 'Beispielbild', 'seite': url, 'datei': l}


def aufnahme_fuer(url, dauer, ziel):
    """Echte Bildschirmaufnahme der Modellseite (Hugging Face/GitHub).
    GEMESSEN 04.10.2026 an zwei Vorbildern: oben laeuft eine echte Aufnahme
    (Webseite, Mauszeiger, Scrollen) - das macht sie glaubwuerdig. Unsere
    Pixabay-Clips zeigten Archive, Straende, Augenaerzte statt des Werkzeugs.
    Ein unsichtbarer Browser (Playwright, Apache 2.0) oeffnet die Seite, ein
    Mauszeiger faehrt darueber, die Seite scrollt langsam zu den Beispielen.
    Gibt den mp4-Pfad oder None zurueck (dann wie bisher Beispielbild/Clip)."""
    import tempfile, shutil as _sh
    if not re.match(r'https?://(github\.com|huggingface\.co)/[\w.-]+/[\w.-]+', url or ''):
        return None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    ordner = Path(tempfile.mkdtemp())
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            # GEMESSEN (Probevideo 04.10.2026): 1280 px breit und Dunkelmodus = winzige
            # Schrift auf dunkler Flaeche, auf dem Handy nicht lesbar. Schmaler + hell.
            kontext = browser.new_context(viewport={'width': 900, 'height': 660}, device_scale_factor=1,
                                          record_video_dir=str(ordner), record_video_size={'width': 900, 'height': 660},
                                          color_scheme='light', locale='en-US')
            beginn = time.time()
            seite = kontext.new_page()
            # GEMESSEN: Auf GitHub zeigte die Aufnahme nur die Dateiliste - direkt zur
            # Beschreibung (README) springen, dort stehen Bilder und Erklaerung.
            seite.goto(url + ('#readme' if 'github.com' in url else ''), wait_until='domcontentloaded', timeout=30000)
            seite.wait_for_timeout(1500)
            geladen = time.time() - beginn
            # Sichtbarer Mauszeiger (die Aufnahme zeigt sonst keinen)
            seite.evaluate("""() => {
                const c = document.createElement('div');
                c.innerHTML = '<svg width="34" height="34" viewBox="0 0 24 24"><path d="M4 2l15 9-7 1.5L8.5 20z" '
                  + 'fill="white" stroke="black" stroke-width="1.5"/></svg>';
                Object.assign(c.style, {position: 'fixed', left: '260px', top: '180px', zIndex: 2147483647,
                  pointerEvents: 'none', transition: 'left 1.8s ease-in-out, top 1.8s ease-in-out'});
                document.body.appendChild(c);
                setTimeout(() => { c.style.left = '450px'; c.style.top = '320px'; }, 200);
                setTimeout(() => { c.style.left = '390px'; c.style.top = '400px'; }, 2200);
            }""")
            for _ in range(max(1, int(dauer * 10))):  # weich scrollen, ~280 px je Sekunde
                seite.mouse.wheel(0, 28)
                seite.wait_for_timeout(100)
            video = seite.video.path()
            kontext.close(); browser.close()
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-ss', f'{geladen:.2f}', '-i', str(video),
                        '-t', f'{dauer:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
                        str(ziel)], check=True)
        return ziel if Path(ziel).exists() and Path(ziel).stat().st_size > 20000 else None
    except Exception as e:
        print('Bildschirmaufnahme nicht moeglich:', url, str(e)[:150])
        return None
    finally:
        _sh.rmtree(ordner, ignore_errors=True)


def demo_stueck(bild, ebene, mini, dauer, ziel):
    """Beispielbild oder Bildschirmaufnahme: unscharf vergroessert als
    Hintergrund, scharf in der Mitte (passt jede Form ein); Mini-Karte oben,
    Text darueber. GIFs laufen als Animation, mp4 (Aufnahme) als Video."""
    if str(bild).endswith('.mp4'):
        ein = ['-i', str(bild)]
    else:
        gif = Image.open(bild).format == 'GIF'
        ein = (['-ignore_loop', '0', '-i', str(bild)] if gif else
               ['-loop', '1', '-framerate', str(FPS), '-i', str(bild)])
    f = (f'[0:v]fps={FPS},split[a][b];'
         f'[a]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},boxblur=24:2,eq=brightness=-0.12[hg];'
         # Vordergrund bleibt zwischen Mini-Karte und sprachgebundenen Akzenten.
         f'[b]scale={LAYOUT["karte"][2] - LAYOUT["karte"][0]}:'
         f'{LAYOUT["karte"][3] - LAYOUT["karte"][1]}:force_original_aspect_ratio=decrease,setsar=1[vg];'
         f'[hg][vg]overlay={(LAYOUT["karte"][0] + LAYOUT["karte"][2]) / 2}-w/2:'
         f'{(LAYOUT["karte"][1] + LAYOUT["karte"][3]) / 2}-h/2[v];'
         f'[v][1:v]overlay=0:0[x];[x][2:v]overlay=0:0,format=yuv420p')
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *ein,
                    '-loop', '1', '-framerate', str(FPS), '-i', str(ebene),
                    '-loop', '1', '-framerate', str(FPS), '-i', str(mini), '-filter_complex', f,
                    '-t', f'{dauer:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', str(ziel)],
                   check=True)


def clip_fuer(suche, schon, laenge, satz=''):
    """Passenden Pixabay-Clip suchen und herunterladen (Pixabay-Regeln:
    Ergebnisse 24 h zwischenspeichern, Clips herunterladen statt verlinken).
    Gibt (pfad, quelle) oder (None, None) zurueck."""
    import os, urllib.request, urllib.parse, hashlib
    schluessel = os.environ.get('PIXABAY_API_KEY')
    if not schluessel or not suche:
        return None, None
    PIXABAY_CACHE.mkdir(exist_ok=True)
    tag = time.strftime('%Y-%m-%d')
    cache = PIXABAY_CACHE / f"suche_{hashlib.sha1((suche + tag).encode()).hexdigest()[:12]}.json"
    if cache.exists():
        daten = json.loads(cache.read_text())
    else:
        url = ('https://pixabay.com/api/videos/?' + urllib.parse.urlencode(
            {'key': schluessel, 'q': suche, 'safesearch': 'true', 'per_page': 20, 'order': 'popular'}))
        daten = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=KENNUNG), timeout=30))
        cache.write_text(json.dumps(daten))
    kandidaten = [h for h in daten.get('hits', [])
                  if h['id'] not in schon and h.get('duration', 0) >= 3 and not UNBRAUCHBAR.search(h.get('tags', ''))
                  and any((h['videos'].get(art) or {}).get('url') for art in ('large', 'medium', 'small'))][:6]
    for hit in waehle(kandidaten, satz):
        # Der zentrale Hochformat-Ausschnitt verliert viel Aufloesung: beste
        # angebotene Fassung nehmen; alte kleinere Cache-Dateien nicht verwechseln.
        v = next(hit['videos'][art] for art in ('large', 'medium', 'small')
                 if (hit['videos'].get(art) or {}).get('url'))
        variante = hashlib.sha1(v['url'].encode()).hexdigest()[:10]
        ziel = PIXABAY_CACHE / f"pixabay_{hit['id']}_{variante}.mp4"
        if not ziel.exists():
            with urllib.request.urlopen(urllib.request.Request(v['url'], headers=KENNUNG), timeout=60) as r:
                ziel.write_bytes(r.read())
        schon.add(hit['id'])
        return ziel, {'quelle': 'Pixabay', 'id': hit['id'], 'seite': hit['pageURL'], 'von': hit.get('user')}
    return None, None


def ass_zeit(s):
    h, r = divmod(s, 3600); m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def angleichen(woerter, skripttext):
    """Woerter aus dem SKRIPT, nur die Zeiten von Whisper. GEMESSEN: Whisper
    hoerte „Lightrix" statt „Lightricks" und „QN" statt „Qwen" - der richtige
    Text steht aber im Skript, die Stimme spricht genau ihn."""
    import difflib
    ziel = skripttext.split()
    norm = lambda x: re.sub(r'[^a-z0-9]', '', x.lower())
    sm = difflib.SequenceMatcher(None, [norm(w['w']) for w in woerter], [norm(z) for z in ziel], autojunk=False)
    aus = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            aus += [{**woerter[i1 + k], 'w': ziel[j1 + k]} for k in range(i2 - i1)]
        elif j2 > j1:  # ersetzt oder von Whisper ueberhoert: Zeit gleichmaessig verteilen
            if i2 > i1:
                s, e = woerter[i1]['s'], woerter[i2 - 1]['e']
            else:
                s = aus[-1]['e'] if aus else 0.0
                e = woerter[i1]['s'] if i1 < len(woerter) else s + 0.3 * (j2 - j1)
            if e <= s:
                e = s + 0.25 * (j2 - j1)
            d = (e - s) / (j2 - j1)
            aus += [{'w': ziel[j1 + k], 's': s + k * d, 'e': s + (k + 1) * d} for k in range(j2 - j1)]
    return aus


def zeiten_ordnen(woerter):
    """Startzeiten nie rueckwaerts. GEMESSEN 24.10.2026 (Langvideo Tesla 40104697671): Whisper-Woerter
    ueberlappen (Ende 1,0 s, naechster Start 0,9 s); ein ueberhoertes Skriptwort dazwischen bekam Start 1,0 s,
    das naechste Wort lag davor -> 'Unbrauchbare Wortzeiten', 8-Minuten-Video nach fertigem Bildplan weg.
    Ein zu frueher Start wird auf den vorigen gehoben; untertitel() zeigt gleich startende Woerter gemeinsam.
    Bewusst NICHT in angleichen(): dessen Quelltext steckt im Stimm-Schluessel (stimm_code_key) - jede Aenderung
    dort machte die fertige, bezahlte Stimme ungueltig."""
    aus, letzter = [], 0.0
    for w in woerter:
        s = max(float(w['s']), letzter)
        aus.append({**w, 's': s, 'e': max(float(w['e']), s)})
        letzter = s
    return aus


def kokoro_ton(s, tempo, laengenziel):
    """Bisherige Kokoro-Stimme je Teil; gemessene Dauer einmal ans Ziel anpassen."""
    from kokoro_onnx import Kokoro
    kokoro = Kokoro('modelle/kokoro-v1.0.onnx', 'modelle/voices-v1.0.bin')
    rate = 24000
    wahl = erzaehlstimme(s) or {}
    stimme = wahl['stimme'] if wahl.get('anbieter') == 'kokoro' else s.get('stimme', 'af_heart')
    regie = kraft_regie([t['text'] for t in s['teile']], wahl.get('staerke', 1.0)) if wahl.get('regie') == 'kraft' else None
    schneller = wahl.get('tempo', 1.0) if wahl.get('anbieter') == 'kokoro' else 1.0
    pausen = sum(x['vor'] + x['nach'] for teil in regie for x in teil) if regie else .25 * len(s['teile'])
    # Gemessene Dauer einmal anpassen; keine Beschleunigung jenseits
    # natuerlicher Grenzen, feste Pausen bleiben in der Rechnung.
    for runde in range(2):
        teile, laengen, marken = [], [], []
        for n, t in enumerate(s['teile']):
            if regie:
                stuecke, start = [], sum(len(x) for x in teile)
                for x in regie[n]:
                    audio, rate = audioqualitaet.sprechen(kokoro, x['text'], stimme, round(tempo * x['faktor'], 3))
                    vor = np.zeros(int(rate * x['vor']), dtype=np.float32)
                    if x.get('effekt'):
                        marken.append((x['effekt'], start + sum(len(y) for y in stuecke) + len(vor)))
                    stuecke += [vor, audio.astype(np.float32), np.zeros(int(rate * x['nach']), dtype=np.float32)]
                teile.append(np.concatenate(stuecke))
            else:
                audio, rate = audioqualitaet.sprechen(kokoro, t['text'], stimme, tempo)
                pause = np.zeros(int(rate * 0.25), dtype=np.float32)
                teile.append(np.concatenate([audio.astype(np.float32), pause]))
            laengen.append(len(teile[-1]) / rate)
        if runde:
            break
        neu = audioqualitaet.tempo_fuer(sum(laengen), laengenziel, tempo, dramaturgie.videoformat(s), pausen)
        if neu == tempo:
            break
        print(f'Ton {sum(laengen):.0f} s, Ziel {laengenziel} s - Tempo {tempo} -> {neu}')
        tempo = neu
    ton = np.concatenate(teile)
    if schneller != 1.0:
        # 02.12.: Hoerprobe Uniqlo lief schon vorher am Deckel 1.25 von tempo_fuer -> +20 % kam nicht an. Darum der
        # fertige Ton per atempo (Tonhoehe bleibt, wie bei Gemini); Short wird entsprechend kuerzer.
        roh = subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'f32le', '-ar', str(rate), '-ac', '1', '-i', '-',
                              '-filter:a', f'atempo={schneller:.3f}', '-f', 'f32le', '-'],
                             input=ton.astype(np.float32).tobytes(), capture_output=True, check=True).stdout
        ton = np.frombuffer(roh, dtype=np.float32).copy()
        laengen = [x / schneller for x in laengen]
        marken = [(art, int(p / schneller)) for art, p in marken]
        tempo = round(tempo * schneller, 3)
    if regie:
        ton = kraft_klang(ton, rate)
        abstand, zuletzt = (KRAFT_LANG_ABSTAND_S if dramaturgie.videoformat(s) == 'lang' else 0) * rate, {}
        for art, p in marken:  # Sounddesign unter die fertige Stimme (Anschwellen endet am Satzbeginn)
            if p - zuletzt.get(art, -abstand - 1) < abstand:
                continue  # Langvideo: sonst Boom alle paar Sekunden - nutzt sich ab
            zuletzt[art] = p
            klang = kraft_effekt(art, rate)
            p = p if art == 'boom' else max(0, p - len(klang))
            stueck = klang[:max(0, len(ton) - p)]
            ton[p:p + len(stueck)] += stueck
        ton = ton / max(1.0, float(np.abs(ton).max()) / .95)
        print(f'Stimme {stimme} als Trailer-Erzaehler mit Sounddesign ({len(marken)} Effekte, Nutzerwahl 15.11.)')
    return ton, rate, laengen, tempo


def kanalprofil(s):
    """Kanalprofil mit Grundeinstellungen (kanalstandard.py) zu s['kanal'], sonst {}."""
    import kanalstandard
    return kanalstandard.nach_name(s.get('kanal')) or {}


def stockclips_erlaubt(s):
    """GEMELDET 08.10.2026 nach dem WeWork-Video: Stockclips (Tastatur, Laptop, 'SALE')
    brechen den gemalten Spielplakat-Look. Kanalprofil 'stockclips': false sperrt sie."""
    return kanalprofil(s).get('stockclips', True) is not False


# Nutzer 15.11.2026 (Hoerproben 1-6 auf Telegram): Business-Shorts sprechen mit der aelteren, "weisen" kostenlosen
# Stimme Kokoro George ("passt zu Geschichten-Erzaehler") - mit mehr Kraft, Wahl "3". Hier statt im Kanalprofil:
# kanaele/*.json steckt im profil_key (entwurf_cache) - eine Aenderung dort haette den geprueften Skript-Vorrat
# verworfen. Nutzer 15.11.: "Moechte auch bei Business-Langvideos die Stimme haben" -> beide Formate.
# Nutzer 02.12.2026: "spricht langsam und leise und hat keine Emotionen, alles um 20% erhoehen" -> tempo, pegel
# (Stimme im Mix) und staerke (Kontraste der kraft_regie) je x1.2. Steht in wahl -> neuer Ton-Schluessel, Skripte bleiben.
KRAFT_STIMMEN = {'Business Origin Stories': {'anbieter': 'kokoro', 'stimme': 'bm_george', 'regie': 'kraft',
                                             'tempo': 1.2, 'pegel': 1.2, 'staerke': 1.2, 'lautheit': -11,
                                             'gewaehlt': '2026-11-15 Hoerprobe 6 (George Trailer + Sounddesign)'}}


def stimmpegel(s):
    """Lautstaerke der Erzaehlstimme im Mix aus erzaehlstimme.pegel (Standard 1.0, erlaubt 0.5-2.0)."""
    w = (erzaehlstimme(s) or {}).get('pegel', 1.0)
    return float(w) if isinstance(w, (int, float)) and not isinstance(w, bool) and 0.5 <= w <= 2.0 else 1.0


def lautheit(s):
    """Ziel-Lautheit (LUFS) des fertigen Videos. Plattformnorm -14; Nutzer 02.12. nach Hoerprobe Business: "noch
    lauter geht" -> je Stimme 'lautheit' (erlaubt -16 bis -9). YouTube regelt lautere Videos auf -14 herunter,
    TikTok/Instagram/Telegram spielen sie lauter ab."""
    w = (erzaehlstimme(s) or {}).get('lautheit', -14)
    return w if isinstance(w, (int, float)) and not isinstance(w, bool) and -16 <= w <= -9 else -14


def erzaehlstimme(s):
    """Erzaehlstimme des Kanals (Profil, sonst Grundeinstellung); unbekannter Kanal -> None."""
    if s.get('kanal') in KRAFT_STIMMEN and kanalprofil(s):  # Nutzer 15.11.: Shorts UND Langvideos
        return dict(KRAFT_STIMMEN[s['kanal']])
    d = kanalprofil(s).get('erzaehlstimme')
    return d if isinstance(d, dict) else None


_KRAFT_WENDUNG = re.compile(r'^(?:but|so|then|yet|until|instead|that|and then|what)\b', re.I)
_KRAFT_ZAHL = re.compile(r'\$|\d|\b(?:million|billion|thousand)\b', re.I)
_KRAFT_AUFRUF = re.compile(r'\b(?:like|share|save|follow|comment)\b', re.I)


def kraft_regie(texte, staerke=1.0):
    """Erzaehler-Regie fuer Kokoro (kann keine Gefuehle spielen, nur Rhythmus): je Teil eine Liste
    {text, faktor (x Grundtempo), vor/nach (Pause s)}. Hook langsamer, Spannungspause vor Wendung/Frage/Zahl, Mitte
    zuegig, Aufloesung gewichtig; Ausrufezeichen statt Punkt laesst Kokoro staerker betonen. Woerter bleiben gleich
    (Untertitel/Zeitmarken vergleichen den Sprechtext). Werte = Hoerprobe 3, vom Nutzer gewaehlt."""
    plan = []
    for n, text in enumerate(texte):
        aufruf = len(_KRAFT_AUFRUF.findall(text)) >= 2
        teil = []
        for satz in [x for x in re.split(r'(?<=[.!?])\s+', text.strip()) if x]:
            stark, effekt = False, None
            if aufruf:
                faktor, vor, nach = 1.0, 0.0, .2
            elif n == 0:
                faktor, vor, nach, stark = .88, 0.0, .45, True
            elif n >= len(texte) - 2:
                faktor, vor, nach = .9, .35, .4
            else:
                faktor, vor, nach = 1.1, 0.0, .15
            if not aufruf and (_KRAFT_WENDUNG.match(satz) or satz.endswith('?')):
                faktor, vor, stark, effekt = min(faktor, .92), max(vor, .5), True, 'anschwellen'
            if not aufruf and _KRAFT_ZAHL.search(satz):
                faktor, vor, stark, effekt = min(faktor, .92), max(vor, .35), True, 'boom'
            if stark and satz.endswith('.'):
                satz = satz[:-1] + '!'
            if not aufruf:  # 02.12.: Kontraste (Tempo-Abweichung, Spannungspausen) verstaerken, Like-Aufruf bleibt
                faktor, vor, nach = (round(1 + (faktor - 1) * staerke, 3), round(vor * staerke, 3),
                                     round(nach * staerke, 3))
            teil.append({'text': satz, 'faktor': faktor, 'vor': vor, 'nach': nach, 'effekt': effekt})
        plan.append(teil)
    return plan


# Nutzer 15.11.2026 nach Hoerprobe 3 (Trailer, "6"): mehr Tiefe/Praesenz, enger Kompressor. Der Hook-Schlag kommt
# schon aus den Video-Effekten (impact auf dem ersten Wort).
# GEMELDET 16.11.2026 (Business-Short): "klingt, als wuerde der Erzaehler in einer Box sitzen" - Ursache das kurze
# Echo aecho 35 ms (Kammfilter = kleiner Raum); in Probe 6 verdeckte das Sounddesign es, Shorts haben keine Musik.
# Nutzer waehlte Probe C: ohne Echo UND ohne Tieferlegung (asetrate*0.92 + atempo klang leicht kuenstlich).
KRAFT_KLANG = ('highpass=f=60,equalizer=f=120:t=q:w=1:g=4,'
               'equalizer=f=3200:t=q:w=1.2:g=4,acompressor=threshold=-24dB:ratio=6:attack=3:release=60:makeup=5,'
               'alimiter=limit=0.89')


KRAFT_LANG_ABSTAND_S = 25  # Langvideo: gleicher Effekt hoechstens alle 25 s (Short: jeder Treffer, ~5 je Video)


def kraft_effekt(art, rate):
    """Sounddesign der Hoerprobe 6: tiefer Boom (fallender Basston) auf Zahlen, dunkles Anschwellen vor Wendungen."""
    if art == 'boom':
        t = np.arange(int(rate * 1.2)) / rate
        f = 55 * np.exp(-t * 1.5)
        return (np.sin(2 * np.pi * np.cumsum(f) / rate) * np.exp(-t * 3.5) * 0.4).astype(np.float32)
    t = np.arange(int(rate * 0.5)) / rate
    rausch = np.convolve(np.random.default_rng(1).standard_normal(len(t)), np.ones(40) / 40, mode='same')
    return (rausch * (t / t[-1]) ** 2 * 0.25).astype(np.float32)


def kraft_klang(ton, rate):
    """Sprecher-Klangkette der Hoerprobe 6 (tiefer, Tiefe, Praesenz, Kompressor, Raum); Lautheit regelt die Mischung spaeter.
    Ohne ffmpeg bleibt der Ton unveraendert (Kuer, darf den Bau nie kippen)."""
    try:
        roh = (np.clip(ton, -1, 1) * 32767).astype('<i2').tobytes()
        aus = subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 's16le', '-ar', str(rate), '-ac', '1', '-i', 'pipe:0',
                              '-af', KRAFT_KLANG.format(rate=rate), '-f', 's16le', '-ar', str(rate), '-ac', '1', 'pipe:1'],
                             input=roh, capture_output=True, check=True, timeout=120).stdout
        neu = np.frombuffer(aus, dtype='<i2').astype(np.float32) / 32767
        return neu if abs(len(neu) - len(ton)) < rate * .05 else ton
    except (OSError, subprocess.SubprocessError, ValueError):
        return ton


SPRECHBLOCK_WOERTER = 380


def sprechbloecke(teile, grenze=SPRECHBLOCK_WOERTER):
    """Lange Videos in Abschnitten sprechen (08.10.2026, erstes Langvideo): ein Aufruf hat
    120 s Zeitlimit, und die Gemini-TTS-Ausgabe ist begrenzt - 9 Minuten Ton passen nicht
    sicher in EINEN Aufruf. Getrennt wird nur zwischen Skriptteilen, nie mitten im Satz;
    ein Short (<= grenze Woerter) bleibt ein einziger Aufruf wie bisher."""
    bloecke, aktuell, n = [], [], 0
    for t in teile:
        w = len(t.split())
        if aktuell and n + w > grenze:
            bloecke.append(' '.join(aktuell))
            aktuell, n = [], 0
        aktuell.append(t)
        n += w
    if aktuell:
        bloecke.append(' '.join(aktuell))
    return bloecke


STIMM_SPEICHER = Path('stimm-cache')  # in GitHub per actions/cache zwischen Laeufen erhalten


def stimm_code_key(wahl):
    """Schluessel fuer den fertigen Ton: nur Code, der den Ton beeinflusst, plus Stimmwahl.
    Vorher hing er am ganzen bauen.py/illustration.py - jede Bild-Aenderung machte die bezahlte
    Stimme ungueltig."""
    import inspect, stimme_gemini
    teile = [Path(stimme_gemini.__file__).read_bytes(), Path(audioqualitaet.__file__).read_bytes()]
    teile += [inspect.getsource(f).encode() for f in (gemini_ton, regie_bloecke, regie_naht, kokoro_ton, sprechbloecke, angleichen,
                                                       laengen_aus_woertern, erzaehlstimme, kraft_regie, kraft_klang, kraft_effekt)]
    teile.append(str(KRAFT_LANG_ABSTAND_S).encode())
    teile.append(KRAFT_KLANG.encode())
    teile.append(json.dumps(wahl or {}, sort_keys=True, ensure_ascii=False).encode())
    return hashlib.sha256(b'\0'.join(teile)).hexdigest()


def regie_bloecke(teile, wahl):
    """Stimm-Regie je Abschnitt (Nutzer 29.10.2026 nach Emotionsprobe: "Kombi von Stimme 7/8", also Schock,
    Spannung, Fluestern, Triumph PLUS Ironie - "wenig lachen"). Aufeinanderfolgende Teile mit gleichem Beat sind
    ein Aufruf. Laute (offizielle Gemini-Tags) nie vor dem ersten Wort (Hook-Regel) und nie im Like-Aufruf.
    Gibt [(text, stil)] zurueck; der Text bleibt sonst woertlich."""
    regie, laute = wahl.get('regie') or {}, wahl.get('laute') or {}
    bloecke = []
    for i, t in enumerate(teile):
        beat = t.get('beat') or 'erklaerung'
        text = t['text'].strip()
        cta = i == len(teile) - 1 and re.search(r'\blike\b.*\bshare\b', text, re.I)
        laut = laute.get(beat, '') if i and not cta else ''
        if i and not laut and beat == 'wendung':
            laut = '<short pause>'
        stil = wahl.get('stil', '') + (f'; THIS PART: {regie[beat]}' if regie.get(beat) and not cta else '')
        if bloecke and bloecke[-1][2] == beat and not laut and not cta:
            bloecke[-1][0] += ' ' + text
        else:
            bloecke.append([(laut + ' ' if laut else '') + text, stil, beat])
    return [(b[0], b[1]) for b in bloecke]


def regie_naht(stuecke, rate, rand_s=0.12):
    """Getrennt gesprochene Abschnitte ohne lange Stille dazwischen und mit gleicher Lautheit aneinander."""
    aus = []
    for x in stuecke:
        laut = np.flatnonzero(np.abs(x) > 0.02)
        if len(laut):
            x = x[max(0, laut[0] - int(rand_s * rate)):laut[-1] + int(rand_s * rate)]
        aus.append(x)
    pegel = [float(np.sqrt(np.mean(x ** 2))) for x in aus if len(x)]
    ziel = float(np.median(pegel)) if pegel else 0
    return [x * min(2.0, ziel / r) if (r := float(np.sqrt(np.mean(x ** 2))) if len(x) else 0) > 0 else x for x in aus]


def gemini_ton(s, wahl, grenzen):
    """Skript per Gemini-TTS; Shorts in EINEM Aufruf, lange Videos in Abschnitten (sprechbloecke).

    GEMELDET 07.10.2026 nach Hoerprobe (Lauf 37680915854): „Stimme 4 ist schon
    dramatisch, ich denke das catcht die Aufmerksamkeit" = Gemini Orus mit
    Trailer-Regie. Kurze Pause vor der Wendung als Regie im Text. Zu lang ->
    tonhoehenerhaltend mit ffmpeg atempo, hoechstens 1,15. Gibt (ton, rate) oder None.
    """
    import stimme_gemini
    teile = []
    for i, t in enumerate(s['teile']):
        teile.append(('<short pause> ' if i and t.get('beat') == 'wendung' else '') + t['text'].strip())
    auftraege = [(block, wahl.get('stil', '')) for block in sprechbloecke(teile)]
    mit_regie = isinstance(wahl.get('regie'), dict) and dramaturgie.videoformat(s) != 'lang'
    if mit_regie:
        auftraege = regie_bloecke(s['teile'], wahl)
    import io
    for alt in STIMM_SPEICHER.glob('*.wav') if STIMM_SPEICHER.is_dir() else []:
        if time.time() - alt.stat().st_mtime > 7 * 86400:  # Cache klein halten
            alt.unlink(missing_ok=True)
    stuecke, rate, modell = [], None, 'Speicher'
    try:
        for block, stil in auftraege:
            # Bezahlte Stimme (seit 09.10.2026): jeder fertige Block wird gespeichert. Faellt Block 3
            # von 4 aus, kostet der naechste Versuch nur noch Block 3 und 4 - vorher gingen die
            # bezahlten Bloecke verloren und Kokoro sprach das ganze Video.
            datei = STIMM_SPEICHER / (hashlib.sha256(json.dumps(
                [block, wahl.get('stimme', 'Orus'), stil], ensure_ascii=False).encode()
            ).hexdigest()[:32] + '.wav')
            if datei.is_file():
                wav = datei.read_bytes()
            else:
                wav, modell = stimme_gemini.sprechen(block, wahl.get('stimme', 'Orus'), stil)
                try:
                    STIMM_SPEICHER.mkdir(parents=True, exist_ok=True)
                    datei.write_bytes(wav)
                except OSError as e:
                    print('Stimmblock nicht gespeichert:', str(e)[:80])
            with wave.open(io.BytesIO(wav)) as w:
                if rate not in (None, w.getframerate()):
                    raise RuntimeError('Abtastraten der Abschnitte passen nicht zusammen')
                rate = w.getframerate()
                stuecke.append(np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768)
    except (RuntimeError, OSError, KeyError) as e:
        print('Gemini-Stimme nicht verfuegbar, Kokoro spricht:', str(e)[:200])
        return None
    if mit_regie:
        stuecke = regie_naht(stuecke, rate)
    ton = np.concatenate(stuecke)
    dauer = len(ton) / rate
    oben = grenzen[1]
    # GEMELDET 08.10.2026 nach dem ersten Video (WeWork): „ein Tick schneller abspielen".
    # Grundtempo aus dem Kanalprofil (erzaehlstimme.tempo, Standard 1.08), zu lang -> mehr,
    # zusammen hoechstens 1.25 (GEMELDET 10.10.2026, Business 1.08: „redet bisschen zu langsam" -> 1.2
    # als Grundtempo, darueber noch Spielraum fuer zu lange Texte); atempo erhaelt die Tonhoehe.
    grund = wahl.get('tempo', 1.08)
    grund = grund if isinstance(grund, (int, float)) and not isinstance(grund, bool) and 1.0 <= grund <= 1.25 else 1.08
    faktor = round(min(1.25, max(grund, dauer / oben if dauer > oben else 1.0)), 3)
    if dauer / faktor < grenzen[0]:
        # GEMESSEN 10.10.2026 (Pilot 38060628587, AI): Orus sprach 96 Woerter in 32 s (3.0 W/s;
        # beim 8/10-Short 2.2 W/s) -> 29,8 s statt mindestens 35 s. Dann hoechstens 10 % langsamer.
        faktor = round(max(0.9, dauer / grenzen[0]), 3)
    global GEMINI_FAKTOR
    GEMINI_FAKTOR = faktor  # fuer messung.json (vorher stand dort der Kokoro-Wert 1.05)
    if faktor != 1.0:
        roh = subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'f32le', '-ar', str(rate), '-ac', '1', '-i', '-',
                              '-filter:a', f'atempo={faktor:.3f}', '-f', 'f32le', '-'],
                             input=ton.tobytes(), capture_output=True, check=True).stdout
        ton = np.frombuffer(roh, dtype=np.float32).copy()
        print(f'Gemini-Stimme {dauer:.0f} s - Tempo x{faktor:.2f}')
    print(f'Erzaehlstimme: Gemini {wahl.get("stimme")} ({modell}), {len(ton) / rate:.1f} s')
    return ton, rate


def laengen_aus_woertern(woerter, teile, gesamt):
    """Abschnittslaengen aus den Wortzeiten (angleichen() liefert genau die Skriptwoerter)."""
    starts, n = [], 0
    for t in teile:
        starts.append(woerter[n]['s'] if n < len(woerter) else gesamt)
        n += len(t['text'].split())
    grenzen = [0.0] + starts[1:] + [gesamt]
    return [max(0.3, b - a) for a, b in zip(grenzen, grenzen[1:])]


def musik_kette(pegel, laenge, pausen=(), stille=0.55):
    """ffmpeg-Filter fuer das Musikbett.

    GEMELDET 07.10.2026: Zuschauer sollen nicht wegwischen; rund 70 % entscheiden in
    den ersten 2 s. Darum kein 1-s-Einblenden mehr (Musik von Bild 1 an da), und vor
    jedem Wendepunkt setzt die Musik ~0,5 s ganz aus - die Stille vor Riser-Ende und
    Impact ist ein Musterbruch. Pausen in den ersten 2 s und am Ende entfallen.
    """
    fenster = [(max(0.0, t - stille), t) for t in sorted(set(pausen)) if 2.0 <= t <= laenge - 1.5]
    kette = (f'loudnorm=I=-18:TP=-3:LRA=7,aresample=48000,volume={pegel},afade=t=in:d=0.05,'
             f'afade=t=out:st={max(0, laenge - 1.2):.3f}:d=1.2')
    if fenster:
        bedingung = '+'.join(f'between(t,{a:.3f},{b:.3f})' for a, b in fenster)
        kette += f",volume=0:enable='{bedingung}'"
    return kette


def zahl_hoechstens(shots, lang):
    """Zahlenmomente je Video: Short 3 (Hook, Wendepunkt, Aufloesung), Langvideo etwa einer je Minute."""
    if not lang:
        return 3
    dauer = sum(x.get('dauer_s', 0) for x in shots)
    return max(3, round(dauer / 60))


def ersatz_grenze(einstellungen, lang=False):
    """Hoechstens so viele Einstellungen mit Ersatzbild: Short 2, Langvideo 20 Prozent.

    GEMESSEN 17.10.2026 (Langvideo Coca-Cola, 84 Einstellungen): 6 Prozent = 6 Ersatzbilder; nach 53
    Einstellungen waren 7 noetig, danach brach jeder Bau ab. In 9 Minuten mit 84 Schnitten faellt ein
    wiederholtes Bild weniger auf als im Short; die Haltezeit-Pruefung (hoechstens 10 s) bleibt.
    GEMESSEN 24.10.2026 (Langvideo Tesla, Lauf 40108211333, 90 Einstellungen): 12 Prozent = 11; bis
    Einstellung 71 waren 13 noetig (Haende, "flagged", echte Gesichter) -> 5 Bauversuche scheiterten dort."""
    return max(2, math.ceil(einstellungen * (.2 if lang else .06)))


def toleranz_ersatz(aus, i, vorherige_id, bildablauf, erlaubt=lambda pfad: True):
    """Nutzerentscheidung 14.10.2026 (Option B): EINMAL je Video ein geprueftes Nachbarbild.

    GEMESSEN 14.10.2026 (Lauf 38608447213): bei 18 Einstellungen und Pflicht 18 sperrte das
    Motivbudget jedes Nachbarbild - eine einzige fehlende Einstellung brach den Bau ab.
    Die Ausnahme steht als motiv_toleranz im Bildablauf; bildplan.pruefen erlaubt dann 17.
    """
    if bildablauf.get('motiv_toleranz'):
        return None
    pfad = nachbar_bild(aus, i, vorherige_id)
    if pfad and erlaubt(pfad):
        bildablauf['motiv_toleranz'] = 1
        return pfad
    return None


def bibliothek_ersatz(kanal, vorherige_id, benutzt, gesperrt=(), text=''):
    """Pfad einer noch ungenutzten Bibliotheks-Illustration dieses Kanals (nicht das Bild davor) oder None."""
    import bibliothek
    for eintrag in bibliothek.katalog():
        # GEMESSEN 14.10.2026 (Lauf 38608447213): Ohne Themenbindung fuellte der Notfall-Ersatz
        # ein Baseball-Video mit zehn Nintendo-Spielkartenbildern. Lieber kein Video als ein falsches.
        if eintrag['kanal'] != kanal or eintrag['id'] in benutzt or not bibliothek.passt_zum_text(eintrag, text):
            continue
        try:
            pfad = bibliothek.bild(eintrag['id'], kanal)
        except ValueError:
            continue
        if bildplan.material_id(pfad) not in {vorherige_id, *gesperrt}:
            benutzt.add(eintrag['id'])
            return pfad
    return None


def illustration_figur(kanal_slug):
    import illustration
    pfad = illustration.FIGUREN / f'{kanal_slug}.jpg'
    return pfad if pfad.is_file() else None


def nachbar_bild(aus, i, vorherige_id, gesperrt=()):
    """Naechste schon gepruefte Illustration fuer Einstellung i, nie das Bild davor oder danach."""
    # GEMESSEN 30.10.2026 (Business Nintendo 41037368167): in der Korrekturrunde lag ill_01 schon bereit (Einstellung 1
    # behalten) - Einstellung 0 nahm genau dieses Bild, Einstellung 9 ebenso ill_10 -> "Gleiches Motiv zu lange
    # gehalten", ganzer Bauversuch verloren. Einstellung i+1 zeigt ihr eigenes ill_(i+1).
    kandidaten = [p for p in Path(aus).glob('ill_*.jpg') if re.fullmatch(r'ill_\d\d\.jpg', p.name)
                  and p.name not in (f'ill_{i:02d}.jpg', f'ill_{i + 1:02d}.jpg')
                  and bildplan.material_id(p) not in {vorherige_id, *gesperrt}]
    return min(kandidaten, key=lambda p: abs(int(p.stem[4:]) - i)) if kandidaten else None


FIGUR_EINSETZEN = {'moeglich': True}  # gilt fuer einen bauen.py-Prozess (= einen Bauversuch)


def szene_auftrag(t, i, letzt, modus, archiv_jahr):
    """Bildauftrag einer Einstellung - eine Quelle fuer den normalen Bau und den Vorab-Bau (VORAB_PARALLEL)."""
    import archivclip
    if i == 0 or letzt:
        szene = t.get('szene') or ('pointing straight at the viewer with a confident grin, close-up, '
                                   'city street at sunset' if i == 0 else 'giving a confident nod to '
                                   'the viewer, half body, rooftop at golden hour')
    else:  # aeltere Skripte ohne Feld szene: Bildsuche + Satz als Szene
        szene = t.get('szene') or f"{t.get('suche', '')}, {t['text'][:120]}"
    if modus == 'foto':
        szene = ('A clearly illustrative reconstruction of a generic period-appropriate '
                 'setting or object, not an actual archive photograph and not a likeness '
                 'of a named historical person. ' + szene)
    if t.get('motiv') and not letzt:
        # Nutzerentscheidung 15.10.2026 (wortgenau): Airbnb-Einstellung 0 sollte ein Wohnzimmer
        # mit Luftmatratze zeigen; erzeugt wurde ein Mann mit Sofas, die Bildpruefung hielt die
        # Matratze fuer ein Nebendetail. Der Kern des Satzes ist Pflicht fuer Bild UND Pruefung.
        szene = f"Key visible subject (must be clearly shown): {t['motiv']}. {szene}"
    # 29.10.2026 (Rolls-Royce 1906): trotz "Edwardian" malte das Bildmodell Roehrenmonitore, moderne
    # Jacken und ein 1950er-Auto. Feste Jahreszahl der Geschichte, nur positiv beschrieben.
    zeit = archiv_jahr or archivclip.jahr(szene)
    if zeit and zeit <= archivclip.JAHR_MAX and not letzt and not archivclip.MODERN.search(szene) \
            and not re.search(r'\b(?:1[89]|20)\d\d\b', szene):
        szene += f', in the year {zeit}, period-accurate {zeit} clothing, furniture, machines and vehicles'
    if LEUTE and not letzt and modus != 'figur':
        szene += f', the people shown are {LEUTE} men and women'
    if i == 0 and H > B:
        # GEMESSEN 28.10.2026 (TikTok GE Vernova/Claude Code TV OS): Abbruch bei 0:01-0:02; das erste
        # Bild war dunkel, unscharf und zeigte niemanden. Ein Gesicht mit Gefuehl haelt den Daumen an.
        szene += (', a person in medium close-up showing a strong readable emotion (shock, despair or '
                  'triumph) at this exact moment, bright high-contrast light, subject fills the frame')
    return szene


# Nutzer 31.10.2026 ("Bilder parallel"): jedes Bild wurde nacheinander gemalt und geprueft, 30-50 s je Stueck,
# ~13 Min. je Bau. Illustrationen der Mitte (Story-Kanaele) entstehen vorab in VORAB_PARALLEL Threads; der Bau
# nimmt ein Vorab-Bild nur bei identischem Auftrag. CF_VORAB_PARALLEL=0 schaltet es ab.
VORAB_PARALLEL = 3


def vorab_starten(s, shots, archiv_jahr, kanal_slug, aus, schon_fertig):
    """{index: (szene, Future)} fuer die gemalten Mitte-Einstellungen; {} wenn abgeschaltet/nicht passend."""
    if int(os.environ.get('CF_VORAB_PARALLEL', VORAB_PARALLEL)) <= 1 or not os.environ.get('CLOUDFLARE_AI_TOKEN') \
            or kanalprofil(s).get('gemalt_nur_rand') or H <= B:
        return {}
    import queue
    import threading
    from concurrent.futures import Future
    # Daemon-Threads statt ThreadPoolExecutor: bricht der Bau ab (ValueError), wartet das Programmende sonst auf
    # alle noch offenen Vorab-Bilder (viele Minuten).
    arbeit = queue.Queue()
    vorab = {'_arbeit': arbeit}
    for i, shot in enumerate(shots):
        t = shot['teil']
        if not 0 < i < len(shots) - 1 or i in schon_fertig or t.get('bildmodus', 'auto') not in ('auto', 'illustration') \
                or t.get('asset') or texte_aufruf(t['text']):
            continue
        szene = szene_auftrag(t, i, False, t.get('bildmodus', 'auto'), archiv_jahr)
        fut = Future()
        vorab[i] = (szene, fut)
        arbeit.put((fut, (szene, aus / f'vorab_{i:02d}.jpg', kanal_slug, t.get('figur', False), False,
                          dramaturgie.videoformat(s)), {'szene_zuerst': True, 'satz': t['text']}))

    def arbeiter():
        while True:
            try:
                fut, args, kw = arbeit.get_nowait()
            except queue.Empty:
                return
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(illustration_mit_ausweg(*args, **kw))
            except BaseException as e:  # noqa: B036 - Ergebnis gehoert dem Bau, nicht dem Thread
                fut.set_exception(e)
    n = int(os.environ.get('CF_VORAB_PARALLEL', VORAB_PARALLEL))
    for _ in range(n):
        threading.Thread(target=arbeiter, daemon=True).start()
    print(f'Vorab-Bau: {len(vorab) - 1} Illustrationen in {n} Threads')
    return vorab


def texte_aufruf(text):
    import texte
    return bool(texte.AUFRUF.search(text or ''))


def vorab_holen(vorab, i, szene, ziel):
    """Fertiges Vorab-Bild bei gleichem Auftrag nach ziel kopieren. None = normaler Bau; False = derselbe Auftrag
    ist vorab schon gescheitert (nicht doppelt versuchen, gleich der Rettungsweg)."""
    eintrag = vorab.pop(i, None) if vorab else None
    if not eintrag or eintrag[0] != szene:
        if eintrag:
            eintrag[1].cancel()
        return None
    try:
        pfad = eintrag[1].result()
    except Exception as e:  # nie den Bau am Vorab-Bild scheitern lassen
        print(f'Einstellung {i}: Vorab-Bild ausgefallen ({type(e).__name__}) - normaler Bau')
        return None
    if not pfad:
        return False
    shutil.copy2(pfad, ziel)
    return Path(ziel)


def vorab_beenden(vorab):
    if vorab:
        for i in [i for i in vorab if i != '_arbeit']:
            vorab.pop(i)[1].cancel()  # noch nicht begonnene Auftraege entfallen
        import queue
        while True:
            try:
                vorab['_arbeit'].get_nowait()
            except queue.Empty:
                break


def illustration_mit_ausweg(szene, ziel, kanal_slug, mit_figur, rand, videoformat, szene_zuerst=False, satz='',
                            pruef_szene=None):
    """Illustration; scheitert das Einsetzen der Kanalfigur, nicht das ganze Video verlieren.

    GEMESSEN 07.10.2026 (Run 37652008678, WeWork, Story 8/10): Figur in neue Szene
    einsetzen scheiterte 5x an Einstellung 0 (Hintergrund der Referenz blieb).
    Anfang/Ende (rand): freigegebenes Originalbild der Kanalfigur (wie modus
    'figur'); Mitte: gepruefte Szene ohne Figur. Kein fremder Hintergrundersatz.
    """
    import illustration
    def versuch(figur):
        try:
            return illustration.bild(szene, ziel, kanal_slug, figur=figur, videoformat=videoformat, satz=satz,
                                     **({'pruef_szene': pruef_szene} if pruef_szene else {}))
        except Exception as e:  # nie den ganzen Videobau kippen
            print('Illustration nicht moeglich:', str(e)[:120])
            return None
    # GEMESSEN 08.10.2026 (Lauf 37760482364): 7x 'Figur nicht einsetzbar', je ~2 min
    # (Szene + 2 Einsetzversuche + Pruefungen) - der Bau lief ins Zeitlimit. Nach dem
    # ersten Fehlschlag im Lauf nicht weiter versuchen.
    if mit_figur and not FIGUR_EINSETZEN['moeglich']:
        ill = None
    else:
        ill = versuch(mit_figur)
    if ill or not mit_figur:
        return ill
    FIGUR_EINSETZEN['moeglich'] = False
    original = illustration.FIGUREN / f'{kanal_slug}.jpg'
    if rand and szene_zuerst:
        # 15.10.2026: Am Anfang zuerst die wortgenaue Szene ohne Figur; das blosse Figurbild zeigt den
        # Satzinhalt nicht (Airbnb-Einstellung 0: 3/10 beim strengen Pruefer).
        print('Figur nicht einsetzbar - wortgenaue Szene ohne Figur zuerst')
        ohne = versuch(False)
        if ohne:
            return ohne
        # GEMESSEN 16.10.2026 (Laeufe 38873412464 Business, 38878792792 KI): das blosse Figurbild als
        # Notloesung fiel in beiden Kanaelen mit 2/10 durch und machte das Video zum Entwurf. Lieber die
        # vereinfachte Szene des Aufrufers (danach gepruefter Nachbar) als ein sicher falsches Bild.
        print('Wortgenaue Szene nicht bestanden - vereinfachte Szene statt Figurbild')
        return None
    if rand and original.is_file():
        print('Figur nicht einsetzbar - Originalbild der Kanalfigur')
        return original
    print('Figur nicht einsetzbar - gepruefte Szene ohne Figur')
    return versuch(False)


def verteilen(offen, ende):
    """Null-Dauer-Woerter gleichmaessig zwischen ihrem ersten Zeitstempel und ende zeigen."""
    start = offen[0]['s']
    schritt = max(ende - start, .01) / len(offen)
    return [dict(x, s=round(start + i * schritt, 3), e=round(start + (i + 1) * schritt, 3))
            for i, x in enumerate(offen)]


def untertitel(woerter, pfad, profil=None, akzente=()):
    """Wort-fuer-Wort-Untertitel: drei Woerter sichtbar, das gesprochene gelb."""
    # GEMESSEN 04.10.2026 am Vorbild (alan.buildz): schmale fette Schrift in
    # Grossbuchstaben, 2-3 Woerter, das gesprochene Wort mit farbigem KASTEN
    # (nicht nur eingefaerbt). Zwei Ebenen mit identischem Text: unten (K) nur
    # der Kasten des aktuellen Worts (BorderStyle 3 = Kasten, alle anderen
    # Woerter unsichtbar), oben (U) die weisse Schrift - so sitzt der Kasten
    # exakt hinter dem Wort. Anton (SIL OFL) liegt in schriften/.
    groesse, zeichen, gruppen_max = (64, 40, 7) if B > H else {
        'kompakt': (84, 14, 2)}.get(profil, (96, 18, 3))
    rand = H - LAYOUT['untertitel_y'] + (40 if profil == 'hoch' and H > B else 0)
    breite = LAYOUT['rechts'] - LAYOUT['links'] - 60
    akzent_groesse = 50 if B > H else 60
    kopf = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {B}\nPlayResY: {H}\nWrapStyle: 2\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, "
            "Bold, BorderStyle, Outline, Shadow, Alignment, MarginV\n"
            # MarginV 520: unten liegen bei TikTok/Shorts Beschreibung und Knoepfe
            f"Style: U,Anton,{groesse},&H00FFFFFF,&H00000000,&H96000000,0,1,5,2,2,{rand}\n"
            f"Style: K,Anton,{groesse},&HFF000000,&H005A2BFF,&HFF000000,0,3,12,0,2,{rand}\n"
            f"Style: A,Montserrat,{akzent_groesse},&H00FFFFFF,&H00140E0A,&H00140E0A,-1,3,10,0,5,0\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Text\n")
    # Whisper kann einzelne Funktionswoerter mit Null-Dauer markieren. Mit dem
    # unmittelbar benachbarten Wort zusammen zeigen, ohne Zeiten zu erfinden.
    normal, offen, letzter_start = [], [], -1
    for roh in woerter:
        w = dict(roh)
        if not isinstance(w['w'], str) or any(isinstance(w[k], bool) or not isinstance(w[k], (int, float))
                or not math.isfinite(w[k]) for k in ('s', 'e')) \
                or not 0 <= w['s'] <= w['e'] or w['s'] < letzter_start:
            raise ValueError('Unbrauchbare Wortzeiten fuer Untertitel')
        letzter_start = w['s']
        if w['s'] == w['e']:
            offen.append(w)
            continue
        if offen:
            if w['s'] - offen[0]['s'] > .7:
                # GEMESSEN 08.10.2026 (Langvideo-Pilot 37826232160): bei 9 Min. Ton liefert Whisper
                # laengere Null-Dauer-Folgen; 4 von 5 Versuchen brachen NUR deshalb ab. Die Woerter
                # werden in IHRER Luecke bis zum naechsten Wort gleichmaessig gezeigt - keine Zeit
                # ausserhalb dessen, was Whisper gemessen hat.
                normal.extend(verteilen(offen, w['s']))
            else:
                w['w'] = ' '.join(x['w'] for x in offen) + ' ' + w['w']
                w['s'] = offen[0]['s']
            offen = []
        if normal and w['s'] == normal[-1]['s']:
            # GEMESSEN 07.10.2026 (Run 37649294220, WeWork): zwei Woerter mit
            # gleichem Start brachen den fertig geprueften Bau ab. Wie bei
            # Null-Dauer gemeinsam zeigen statt Zeiten zu erfinden.
            normal[-1]['w'] += ' ' + w['w']
            normal[-1]['e'] = max(normal[-1]['e'], w['e'])
            continue
        normal.append(w)
    if offen:
        if not normal or offen[-1]['e'] - normal[-1]['e'] > .7:
            # Am Ende: hoechstens 0,35 s je Wort hinter dem letzten Zeitstempel.
            normal.extend(verteilen(offen, offen[-1]['e'] + .35 * len(offen)))
        else:
            normal[-1]['w'] += ' ' + ' '.join(x['w'] for x in offen)
            normal[-1]['e'] = max(normal[-1]['e'], offen[-1]['e'])
    # GEMESSEN: Whisper trennt Zahlen („16" + „,000") - wieder zusammenfuegen.
    zusammen = []
    for w in normal:
        if not isinstance(w['w'], str) or not 0 <= w['s'] < w['e'] \
                or (zusammen and w['s'] < zusammen[-1]['s']):
            raise ValueError('Unbrauchbare Wortzeiten fuer Untertitel')
        if zusammen and w['w'][:1] in ',.%' and len(w['w']) > 1:
            zusammen[-1] = {**zusammen[-1], 'w': zusammen[-1]['w'] + w['w'], 'e': w['e']}
        else:
            zusammen.append(dict(w))
    woerter = zusammen
    # GEMELDET: „Animationstext springt manchmal willkuerlich". Ursache: Das
    # gesprochene Wort wurde IN der zentrierten Zeile vergroessert - die
    # Nachbarwoerter rutschten bei jedem Wort; lange Dreiergruppen brachen um.
    # Jetzt: Gruppen nach Zeichen (max. 18, ohne Umbruch, Satzende = neue
    # Gruppe), das Wort nur farbig; ein „Pop" der GANZEN Zeile je neuer Gruppe.
    # GEMESSEN 12.11.2026 (American Airlines): "CEO C. R. Smith" wurde "CEO C" | "R" | "SMITH" - der Punkt einer
    # Initiale (oder von Mr./Dr./Jr./St.) ist kein Satzende; die Initiale behaelt ihren Punkt.
    initiale = lambda x: re.fullmatch(r'"?(?:[A-Za-z]\.)+|(?:Mr|Mrs|Ms|Dr|Jr|Sr|St)\.', x.strip()) is not None
    zeig = lambda x: re.sub(r'[{}\\\r\n]', '', x.strip(',!?;:"') if initiale(x)
                            else x.strip('.,!?;:"')).upper()
    font = schrift(groesse, str(SCHRIFTEN / 'Anton-Regular.ttf'))
    gruppen, g = [], []
    for w in woerter:
        laenge = sum(len(zeig(x['w'])) + 1 for x in g) + len(zeig(w['w']))
        candidate = ' '.join(zeig(x['w']) for x in g + [w])
        if g and (laenge > zeichen or len(g) == gruppen_max or (g[-1]['w'][-1:] in '.!?' and not initiale(g[-1]['w']))
                  or w['s'] - g[-1]['e'] > .7 or font.getlength(candidate) > breite):
            gruppen.append(g)
            g = []
        g.append(w)
    if g:
        gruppen.append(g)
    zeilen = []
    index = 0
    for gruppe in gruppen:
        text = ' '.join(zeig(x['w']) for x in gruppe)
        # GEMESSEN 28.10.2026 (TikTok-Analyse GE Vernova / Claude Code TV OS): die meisten wischten bei 0:01-0:02
        # weg (Schnitt 4-7 s, 2-5 % bis zum Ende). In den ersten Sekunden steht der Hook deshalb gross in der
        # Bildmitte statt klein unten - wer im Feed vorbeiwischt, liest ihn sofort.
        hook = H > B and gruppe[0]['s'] < HOOK_TEXT_S
        gfont = int(groesse * 1.5) if hook else groesse
        while schrift(gfont, str(SCHRIFTEN / 'Anton-Regular.ttf')).getlength(text) > breite and gfont > 52:
            gfont -= 2
        if schrift(gfont, str(SCHRIFTEN / 'Anton-Regular.ttf')).getlength(text) > breite:
            raise ValueError('Untertitel enthaelt ein zu langes Wort fuer lesbare Darstellung')
        position = (f'{{\\an5\\pos({LAYOUT["mitte"]},{int(H * .45)})\\fs{gfont}}}' if hook
                    else f'{{\\an2\\pos({LAYOUT["mitte"]},{H - rand})\\fs{gfont}}}')
        for j, w in enumerate(gruppe):
            pop = position
            weg, da = '{\\3a&HFF&}', '{\\3a&H00&}'  # Kasten aus / an
            kasten = pop + (weg + ' ').join((da if x is w else weg) + zeig(x['w']) for x in gruppe)
            text = pop + ' '.join(zeig(x['w']) for x in gruppe)
            i = index
            index += 1
            ende = min(woerter[i + 1]['s'], w['e'] + .25) if i + 1 < len(woerter) else w['e'] + .25
            if ende <= w['s']:
                raise ValueError('Ueberlappende oder doppelte Wortzeiten')
            zeilen.append(f"Dialogue: 0,{ass_zeit(w['s'])},{ass_zeit(ende)},K,{kasten}")
            zeilen.append(f"Dialogue: 1,{ass_zeit(w['s'])},{ass_zeit(ende)},U,{text}")
    for a in akzente:
        text = re.sub(r'[{}\\\r\n]', '', a['text'])
        f, lines, ax, ay = bildtext_layout(text, profil)
        tags = f'{{\\an5\\pos({ax},{ay})\\fs{f.size}\\fad(100,150)}}'
        anzeige = r'\N'.join(lines)
        zeilen.append(f"Dialogue: 2,{ass_zeit(a['s'])},{ass_zeit(a['e'])},A,{tags}{anzeige}")
    Path(pfad).write_text(kopf + '\n'.join(zeilen) + '\n', encoding='utf-8')


def nur_textkarte(t, shot):
    """Wuerde die Erklaergrafik nur die gesprochenen Woerter in Kaesten zeigen ('kernsatz')?

    GEMESSEN 29.10.2026 (KI-Lauf 40841805427, Wasserzeichen): 9 von 14 Bildern beanstandet, Textkarten wie
    "HOW YOU'D GUESS" 2-3/10 ("zeigt lediglich eine Textbox"). Nutzerentscheidung 29.10.: statt reiner Textkarten
    die geplante gemalte Szene (mit Parallax); Screenshots und Grafiken mit Gegenstand/Zahl/Vergleich bleiben."""
    import erklaergrafik
    art = erklaergrafik.layout(t.get('text', ''), shot.get('phase_text', ''))
    # GEMESSEN 29.10.2026 (KI 40917784096): "Claude's MCP could cut that, but there's a catch" wurde Warnschild +
    # Satz (3/10, "lediglich eine Warnungstafel und Text"). Ein angekuendigter Haken ist ein Teaser, keine Warnung;
    # echte Warnsaetze ("prompt injection risk") bestanden und bleiben Grafik.
    teaser = art == 'warnung' and re.search(r'\b(?:catch|caveat|downside)\b', t.get('text', ''), re.I) \
        and not re.search(r'\b(?:risks?|wrong|outdated|verify|careful|warning|expose\w*)\b', t.get('text', ''), re.I)
    return bool(t.get('szene') or t.get('motiv')) and (art == 'kernsatz' or bool(teaser))


# GEMESSEN 06.11.2026 (KI 42187352585, Preisthema): drei Saetze mit "bills/paid/price" bekamen dreimal dieselbe
# "LLM BILL"-Rechnungsgrafik (Einstellungen 1, 5, 13). Feste Grafiken mit immer gleichem Bild nur einmal je Video;
# danach die geplante gemalte Szene. Vergleich, Balken, Zahlen und Chat-Frage zeigen je Satz anderes und bleiben.
FESTE_GRAFIKEN = ('rechnung', 'schluessel', 'download', 'daten', 'ausgabe', 'warnung')
GRAFIK_ARTEN = set()


def grafik_wiederholt(t, shot):
    import erklaergrafik
    art = erklaergrafik.layout(t.get('text', ''), shot.get('phase_text', ''))
    return art in FESTE_GRAFIKEN and art in GRAFIK_ARTEN and bool(t.get('szene') or t.get('motiv'))


def erklaergrafik_zahlen(t):
    import erklaergrafik
    return bool(erklaergrafik.zahlen(t.get('text', '')))


def grafik_merken(t, shot):
    import erklaergrafik
    GRAFIK_ARTEN.add(erklaergrafik.layout(t.get('text', ''), shot.get('phase_text', '')))


def clip_code_key(s):
    """Einzige Formel fuer den Clip-Cache; Tests rufen sie auf statt sie abzuschreiben."""
    return hashlib.sha256(Path(__file__).read_bytes() + Path(prompts.__file__).read_bytes()
                          + Path(audioqualitaet.__file__).read_bytes()
                          + Path(dramaturgie.__file__).read_bytes()
                          + Path(motivbudget.__file__).read_bytes()
                          + Path(parallax.__file__).read_bytes()
                          + Path(__file__).with_name('archivclip.py').read_bytes()
                          + Path(__file__).with_name('illustration.py').read_bytes()
                          + Path(__file__).with_name('infografik.py').read_bytes()
                          + themen_grafikcode(s)
                          + Path(__file__).with_name('bibliothek.py').read_bytes()
                          + (Path(__file__).resolve().parents[1] / 'assets/illustrationen/katalog.json').read_bytes()
                          ).hexdigest()


def themen_grafikcode(s):
    """Code themengebundener Diagramme nur in den Cache-Schluessel, wenn das Skript sie nutzt.

    GEMESSEN 14.10.2026: Eine Bigarrow-Aenderung machte alle 13 fertigen Panasonic-Clips
    ungueltig; der Business-Lauf musste jedes Bild neu erzeugen und lief ins Zeitlimit.
    """
    typen = {v.get('grafik_typ') for t in s.get('teile', []) for v in (t.get('bildfolge') or [])}
    typen |= {t.get('grafik_typ') for t in s.get('teile', [])}
    return b''.join(Path(__file__).with_name(f'{typ}_bildfolge.py').read_bytes()
                    for typ in ('bigarrow', 'docling') if typ in typen)


def main(skript_pfad, aus, vorlage=None):
    import rendercache
    aus = Path(aus); aus.mkdir(parents=True, exist_ok=True)
    s = json.loads(Path(skript_pfad).read_text(encoding='utf-8'))
    import texte
    # Nutzer 26.10.2026: Kommentarfrage + Folgen-Grund gesprochen. Erst hier, damit Fakten-/Storypruefung
    # ihn nie als Behauptung werten; gilt gleich fuer neue Skripte, Vorrat und Korrekturlaeufe.
    s = texte.mit_schluss(s)
    global LEUTE
    LEUTE = herkunft_leute(s)
    PORTRAETS['genutzt'] = 0
    if LEUTE:
        print(f'Figuren: {LEUTE} (Herkunft laut Wikipedia)', flush=True)
    if os.environ.get('CF_BILDSPEICHER_BASIS'):
        # Gepruefte Bilder je Thema ausserhalb des Versuchsordners: ein gescheiterter Bau (auch nach einer
        # Codeaenderung) setzt dort fort, wo er gescheitert ist (Nutzerentscheidung 17.10.2026).
        import entwurf_cache
        import illustration
        illustration.SPEICHER = Path(os.environ['CF_BILDSPEICHER_BASIS']) / entwurf_cache.bildspeicher_name(s.get('thema'))
    format_setzen(dramaturgie.videoformat(s))
    REGELN[:] = s.get('regeln', [])
    beginn = time.time()
    zeiten.clear()
    code_key = clip_code_key(s)
    cache = rendercache.laden(vorlage) if vorlage else {}
    if vorlage and Path(vorlage).resolve() == aus.resolve():
        raise ValueError('Korrektur braucht einen eigenen Ausgabeordner')
    if cache:
        for p in Path(vorlage).iterdir():
            if p.is_file() and ((p.suffix in ('.wav', '.png', '.jpg', '.mp4') and p.name != 'short.mp4')
                                or p.name == 'woerter.json'):
                shutil.copy2(p, aus / p.name)
    wahl = erzaehlstimme(s)
    # Andere Stimme = anderer Ton: eigener Cache-Schluessel (Kokoro-Ton nie fuer Gemini halten).
    ton_key = stimm_code_key(wahl)
    akey = rendercache.audio_key(dict(s, stimme=f"gemini:{wahl.get('stimme')}") if wahl else s, ton_key)
    audio_cache = cache.get('audio') or {}
    audio_ok = (audio_cache.get('key') == akey
                and rendercache.dateien_ok(aus, ['stimme.wav', 'woerter.json'])
                and len(audio_cache.get('laengen', [])) == len(s['teile']))
    zeiten['stimme_wiederverwendet'] = audio_ok

    if audio_ok:
        rate, laengen, tempo = audio_cache['rate'], audio_cache['laengen'], audio_cache['tempo']
        zeiten['erzaehlstimme'] = audio_cache.get('erzaehlstimme', '?')
        # auch gespeicherte Zeiten aus Laeufen vor dem Fix (Stimme bleibt, nur die Reihenfolge wird repariert)
        woerter = zeiten_ordnen(json.loads((aus / 'woerter.json').read_text(encoding='utf-8')))
    else:
        tempo = s.get('tempo', 1.05)
        laengenziel = dramaturgie.laengen(s)
        with messen('stimme'):
            gemini = gemini_ton(s, wahl, laengenziel) if wahl and wahl.get('anbieter') == 'gemini' else None
            if gemini:
                ton, rate = gemini
                # GEMESSEN 11.10.2026 (Run 38124657997): Log „Tempo x1.24", messung.json zeigte 1.05
                tempo = GEMINI_FAKTOR
                laengen = None  # folgt aus den Wortzeiten
                zeiten['erzaehlstimme'] = f"gemini:{wahl.get('stimme', 'Orus')}"
            else:
                k_stimme = wahl['stimme'] if (wahl or {}).get('anbieter') == 'kokoro' else s.get('stimme', 'af_heart')
                zeiten['erzaehlstimme'] = f"kokoro:{k_stimme}"
                if wahl:
                    akey = rendercache.audio_key(s, ton_key)  # Rueckfall Kokoro: passender Schluessel
                ton, rate, laengen, tempo = kokoro_ton(s, tempo, laengenziel)
        with wave.open(str(aus / 'stimme.wav'), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
            w.writeframes((np.clip(ton, -1, 1) * 32767).astype(np.int16).tobytes())

        with messen('zeitmarken'):
            from faster_whisper import WhisperModel
            modell = WhisperModel('base.en', device='cpu', compute_type='int8')
            # Ton direkt aus dem Speicher (16 kHz); umgeht die PyAV-Dateilesung.
            n16 = int(len(ton) * 16000 / rate)
            ton16 = np.interp(np.linspace(0, len(ton) - 1, n16), np.arange(len(ton)), ton).astype(np.float32)
            segs, _ = modell.transcribe(ton16, word_timestamps=True)
            woerter = [{'w': x.word.strip(), 's': x.start, 'e': x.end} for seg in segs for x in seg.words]
        woerter = zeiten_ordnen(angleichen(woerter, ' '.join(t['text'] for t in s['teile'])))
        (aus / 'woerter.json').write_text(json.dumps(woerter), encoding='utf-8')
        if laengen is None:  # Gemini: ein durchgehender Ton, Abschnitte aus den Wortzeiten
            laengen = laengen_aus_woertern(woerter, s['teile'], len(ton) / rate)
    zeiten['tempo'] = tempo
    audio_zustand = {'key': akey, 'rate': rate, 'laengen': laengen, 'tempo': tempo,
                     'erzaehlstimme': zeiten.get('erzaehlstimme', '?')}

    def zwischenstand(plan):
        # Nutzer 24.10.2026: ein neuer Versuch setzt genau dort fort, wo der alte scheiterte - Stimme und jede
        # fertige Bildplan-Etappe sofort sichern (vorher erst nach den Untertiteln: Tesla-Langvideo plante neu).
        # Fertige Clips des Vorversuchs mitnehmen; ihre Schluessel werden beim Wiederverwenden geprueft.
        rendercache.speichern(aus, {'audio': audio_zustand, 'bildplan': plan, 'stuecke': dict(cache.get('stuecke') or {})})
    zwischenstand((cache.get('bildplan') or {}))
    shots, plan_cache = bildplan.vorbereiten(s, laengen, woerter, cache, fortschritt=zwischenstand)
    zwischenstand(plan_cache)
    visuell = dict(s, teile=[shot['teil'] for shot in shots])
    (aus / 'bildplan.json').write_text(json.dumps(shots, indent=2), encoding='utf-8')
    akzente = dramaturgie.akzente(s['teile'], woerter, laengen)
    untertitel(woerter, aus / 'untertitel.ass', s.get('untertitel_profil'), akzente)
    (aus / 'dramaturgie.json').write_text(json.dumps({
        'videoformat': dramaturgie.videoformat(s), 'akzente': akzente,
        'beats': [{'teil': i, 's': round(sum(laengen[:i]), 2), 'dauer_s': round(d, 2),
                   'beat': t.get('beat'), 'bildmodus': t.get('bildmodus', 'auto')}
                  for i, (t, d) in enumerate(zip(s['teile'], laengen))]}, indent=2), encoding='utf-8')
    # GEMESSEN 09.10.2026: Fiel die bezahlte Orus-Stimme aus (Kontingent/5-EUR-Limit), sprach Kokoro
    # - und niemand erfuhr es. Jetzt steht die echte Stimme in messung.json; freigabe.py warnt.
    zeiten['stimme_ersatz'] = bool(wahl and wahl.get('anbieter') == 'gemini'
                                   and not str(zeiten.get('erzaehlstimme', '')).startswith('gemini:'))
    zustand = {'audio': audio_zustand, 'bildplan': plan_cache, 'stuecke': {}}
    # Auch bei einem spaeteren Bildfehler Stimme und Regie wiederverwenden.
    rendercache.speichern(aus, zustand)
    bildablauf = {'videoformat': dramaturgie.videoformat(s), 'einstellungen': [],
                 'motive_min': bildplan.motivziel(s)}
    zeiten['stuecke_wiederverwendet'] = 0
    zeiten['stuecke_neu'] = 0

    # Je Abschnitt ein eigenes Stueck: Clip (zugeschnitten auf 9:16) mit
    # Schrift-Ebene darueber - oder Farbverlauf, wenn kein Clip passt.
    quellen, schon, liste, hg_clip = [], set(), [], None
    benutzte_fotos = set()
    benutzte_demos = set()
    benutzte_abschnitte = set()  # seitenbild: jeder Absatz der Quellseite hoechstens einmal
    # Beanstandetes Material beim erneuten Auswaehlen ausschliessen.
    if cache:
        for e in cache.get('stuecke', {}).values():
            schon.update(q['id'] for q in e.get('quellen', []) if q.get('quelle') == 'Pixabay' and 'id' in q)
            benutzte_fotos.update(e.get('fotos', []))
            benutzte_demos.update(q['datei'] for q in e.get('quellen', [])
                                if q.get('quelle') == 'Beispielbild' and q.get('datei'))
    kartenvideo = any(str(t.get('quelle_url', '')).startswith('http') for t in s['teile'])
    with messen('clips_und_stuecke'):
        ereignisse = [(0.0, 'impact')] if H > B else []
        musikpausen = []  # Wendepunkte: Musik setzt kurz davor aus (Stille als Musterbruch)
        geraeusche = []  # (sekunde, mp3) passend zur Szene, hoechstens 3
        bild_ersatz = 0  # Einstellungen mit gepruefter Nachbar-Illustration statt eigenem Bild
        benutzte_bibliothek = set()  # Notfall-Ersatz aus der Bibliothek: jedes Bild hoechstens einmal
        logos, letztes_werkzeug = {}, ''  # AI-Kanal: Logo je Werkzeug, einmal am Abschnittsanfang
        import vorschaubild
        kopf_firma = vorschaubild.name(s)[:40] if kanalprofil(s).get('ueberschrift') == 'firma' else ''
        # GEMESSEN 08.10.2026 (Langvideo-Pilot 37831023275): bei ~85 Einstellungen waren 2 Ersatzbilder
        # nach 4 Einstellungen verbraucht -> Abbruch. Anteil statt fester Zahl (Short weiter 2).
        ersatz_max = ersatz_grenze(len(shots), lang=dramaturgie.videoformat(s) == 'lang')
        stock_erlaubt = stockclips_erlaubt(s)
        vorherige_id = None  # Bild-Fingerabdruck der direkt vorherigen Einstellung
        benutzte_materialien = set()
        kanal_slug = re.sub(r'[^a-z0-9]+', '-', s.get('kanal', '').lower()).strip('-')
        # Nutzer 23.10.2026 (Bildsprache): hoechstens 3 gesprochene Betraege gross UEBER der gemalten Szene (Hook,
        # Wendepunkt, Aufloesung). Probe 24.10. am Moderna-Short: "$2 billion" 3->8/10, "27 million shares" 1->8/10.
        # Nur Story-Kanaele; der KI-Kanal malt die Mitte ohnehin nicht (gemalt_nur_rand).
        # 25.10.2026 auch Langvideo (Tesla-Entwurf: "7,5 Millionen" als Meeting -> 2/10; Nutzer: "die sind gut aber
        # koennen trotzdem noch besser werden"): etwa ein Zahlenmoment je Minute statt drei.
        import erklaergrafik
        zahl_slots = (erklaergrafik.zahl_momente([(x['teil']['text'], x.get('phase_text', '')) for x in shots],
                                                 zahl_hoechstens(shots, lang=B > H))
                      if not kanalprofil(s).get('gemalt_nur_rand') else {})
        FORTSCHRITT['plaetze'] = sorted((t['platz'] for t in s['teile'] if t.get('platz')), reverse=True)
        FORTSCHRITT['aktuell'] = None
        # Nutzerentscheidung 29.10.2026: allgemeine Szenen als gemeinfreie Archivclips (eingefaerbt + gemalt).
        # Kanaluebergreifend zuletzt gelieferte Clips nicht wiederholen (archivclip.zuletzt_genutzt, 04.11.2026).
        import archivclip
        # Die Fehlserien-Bremse (08.11.2026) war fuer Langvideos gedacht (122 Bewertungen); im Short begrenzt schon
        # WITZ_VERSUCHE, dort beendete sie die Suche nach 3 von 4 Versuchen (Shein 09.11.: 0 Clips).
        archivclip.FEHLSERIE_MAX['witz'] = archivclip.WITZ_FEHLSERIE_LANG if B > H else 99
        archiv_zahl, archiv_letzt, archiv_benutzt = 0, -9, archivclip.zuletzt_genutzt()
        witz_zahl = witz_versuche = 0
        archiv_jahr = archivclip.story_jahr(*(x['teil'].get('text') for x in shots))
        reaktion_bilder = set()  # Hook-Ersatz "Gesicht mit Gefuehl" (bildbezug bewertet das Gefuehl)
        dreh = drehclips(shots, s.get('kanal'), zahl_slots)
        schon_fertig = {i for i, shot in enumerate(shots) if cache.get('stuecke', {}).get(str(i), {}).get('key')
                        == rendercache.stueck_key(visuell, i, shot['dauer_s'], code_key)}
        vorab = vorab_starten(s, shots, archiv_jahr, kanal_slug, aus, schon_fertig)
        for i, shot in enumerate(shots):
            t, dauer, t0 = shot['teil'], shot['dauer_s'], shot['s']
            # 18 Schnitte sind keine 18 Motive: auch nicht benachbarte Wiederholungen zaehlen.
            verbleibend = len(shots) - i - 1
            mindest = bildablauf['motive_min'] - bildablauf.get('motiv_toleranz', 0)
            gesperrt = (benutzte_materialien if motivbudget.neues_noetig(
                benutzte_materialien, verbleibend, mindest) else set())
            def motiv_ok(pfad):
                return bool(pfad) and motivbudget.erlaubt(bildplan.material_id(pfad),
                    benutzte_materialien, verbleibend, mindest)
            ersatz0 = bild_ersatz
            import bildvision
            ausfall0 = bildvision.AUSFAELLE
            phasenstart = i == 0 or shots[i - 1]['phase'] != shot['phase']
            FORTSCHRITT['aktuell'] = t.get('platz') or FORTSCHRITT['aktuell']
            if phasenstart and (t.get('platz') == 1 or (i > 0 and t.get('beat') == 'wendung')):
                ereignisse += [(t0, 'riser'), (t0, 'impact')]
                musikpausen.append(t0)
            if phasenstart and i > 0 and str(t.get('geraeusch') or '').strip() and len(geraeusche) < 3:
                pfad, nennung = geraeusch_holen(t['geraeusch'])
                if pfad:
                    geraeusche.append((t0 + 0.15, pfad))
                    quellen.append({'quelle': 'Geraeusch', 'seite': 'Freesound via Openverse (CC0)',
                                    'nennung': nennung})
            key = rendercache.stueck_key(visuell, i, dauer, code_key)
            alt = cache.get('stuecke', {}).get(str(i), {})
            # GEMESSEN 17.10.2026 (Enron, Lauf 39017190861): Der zweite Bau uebernahm Einstellung 8 samt
            # einmaliger Ausnahme aus dem Cache, vergass sie aber - Einstellung 9 bekam eine zweite Ausnahme.
            alt_toleranz = bool(alt.get('toleranz')) and not bildablauf.get('motiv_toleranz')
            # GEMESSEN 06.11.2026 (Ford-Langvideo): 13 Notfall-Ersatzbilder aus einem Anbieterausfall lagen im
            # Teilbau - der naechste Lauf haette sie wieder uebernommen. Ersatz ist letzte Rettung: beim
            # naechsten Bau zuerst wieder ein echtes, passendes Bild versuchen.
            if alt.get('key') == key and not alt.get('ersatz') \
                    and rendercache.dateien_ok(aus, alt.get('dateien', [])) \
                    and motivbudget.erlaubt(alt.get('material_id'), benutzte_materialien,
                                           verbleibend, mindest - alt_toleranz):
                if alt_toleranz:
                    bildablauf['motiv_toleranz'] = 1
                liste += [f"file '{n}'" for n in alt['dateien']]
                quellen += alt.get('quellen', [])
                ereignisse += [(t0 + sek, art) for sek, art in alt.get('ereignisse', [])]
                zustand['stuecke'][str(i)] = alt
                bildablauf['einstellungen'].append(dict(shot, teil=None,
                    material_id=alt.get('material_id'), material_art=alt.get('material_art'),
                    logo=bool(alt.get('logo')), fest=bool(alt.get('fest')), reaktion=bool(alt.get('reaktion')),
                    vorgeprueft=alt.get('vorgeprueft'), zitat_belegt=bool(alt.get('zitat_belegt'))))
                zeiten['stuecke_wiederverwendet'] += 1
                # GEMESSEN 09.10.2026 (Aurelio, Nutzer 6/10): Jeder Neuversuch des Baus begann wieder
                # bei 0 Ersatzbildern; aus dem Cache uebernommene Ersatzbilder zaehlten nicht. Ergebnis:
                # 6 doppelt genutzte Bilder in 21 Einstellungen statt hoechstens 2.
                bild_ersatz += 1 if alt.get('ersatz') else 0
                vorherige_id = alt.get('material_id')
                benutzte_materialien.add(vorherige_id)
                rendercache.speichern(aus, zustand)
                continue
            zeiten['stuecke_neu'] += 1
            toleranz0 = bildablauf.get('motiv_toleranz', 0)
            l0, q0, e0 = len(liste), len(quellen), len(ereignisse)
            fotos0 = set(benutzte_fotos)
            def merken():
                # 06.11.2026: Screenshot, dessen markierter Abschnitt jedes gesprochene Zitat woertlich enthaelt.
                # Erst beim Aufruf auswerten - modus/fq stehen erst nach der Bildwahl dieser Einstellung fest.
                zitat = bool(modus == 'seite' and isinstance(fq, dict) and fq.get('zitat_belegt'))
                zustand['stuecke'][str(i)] = {'key': key,
                    'dateien': [z[6:-1] for z in liste[l0:]], 'quellen': quellen[q0:],
                    'ereignisse': [(sek - t0, art) for sek, art in ereignisse[e0:]],
                    'fotos': sorted(benutzte_fotos - fotos0),
                    'material_id': material_hash, 'material_art': material_art,
                    'ersatz': bild_ersatz > ersatz0, 'logo': bool(logo), 'reaktion': i in reaktion_bilder,
                    'toleranz': bildablauf.get('motiv_toleranz', 0) > toleranz0, 'fest': fest,
                    'vorgeprueft': clip_note, 'zitat_belegt': zitat}
                # Der Schlusspruefer muss unser eigenes Abschnittslogo vom Bildinhalt unterscheiden koennen.
                bildablauf['einstellungen'].append(dict(shot, teil=None,
                    material_id=material_hash, material_art=material_art, logo=bool(logo), fest=fest,
                    reaktion=i in reaktion_bilder, vorgeprueft=clip_note, zitat_belegt=zitat))
                (aus / 'bildablauf.json').write_text(json.dumps(bildablauf, indent=2), encoding='utf-8')
                rendercache.speichern(aus, zustand)
            stueck = aus / f'stueck_{i:02d}.mp4'
            ebene = aus / f'ebene_{i:02d}.png'
            modus = t.get('bildmodus', 'auto')
            # GEMESSEN 23.10.2026 (Lauf 39982100730, OpenShell): Quellseiten-Screenshot und Erklaergrafik entstehen
            # nur aus Satz und Quellseite. Zwei Bildkorrekturen planten sie neu - gleiche Bilder, gleiche Ablehnung,
            # ~9 Min. Budget. fest=True sagt nachbessern.py, dass eine Bildkorrektur hier nichts aendert.
            fest = False
            if modus == 'stock' and not stock_erlaubt:
                modus = 'illustration'  # gemalte Szene statt Stockclip (Kanalvorgabe)
            logo = None
            karte = karte_fuer(t.get('quelle_url')) if modus in ('auto', 'karte') else None
            if modus == 'karte' and not karte:
                # GEMESSEN 10.10.2026 (Pilot 37990152213): Planer setzte 'karte' fuer eine Preisseite
                # (keine GitHub/HF-Karte moeglich) - es wurde gar kein Bild versucht, 4x Bauabbruch.
                modus = 'illustration'
            if karte and (bildplan.material_id(karte) in {vorherige_id, *benutzte_materialien} or not motiv_ok(karte)):
                print(f'Einstellung {i}: gleiche Quellseite wie davor - gemalte Szene')
                karte, modus = None, 'illustration'
            textkarte_rueckfall = weiche = False
            if kanalprofil(s).get('gemalt_nur_rand') and 0 < i < len(shots) - 1 and not karte \
                    and modus in ('auto', 'illustration', 'stock', 'foto', 'figur'):
                # Nutzerentscheidung 15.10.2026 (KI-Kanal, Kosten sparen): gemalt nur Anfang und Aufruf.
                # Dazwischen echte Screenshots (demo) bzw. die lokal gerenderte Erklaergrafik zum Satz -
                # kein Cloudflare-Bild, keine Gemini-Bildpruefung. Gemalte Laptop-Szenen bekamen beim
                # Schlusspruefer 2-4/10, Erklaergrafiken an denselben Saetzen 8-10/10.
                if re.match(r'https?://(github\.com|huggingface\.co)/', t.get('quelle_url') or ''):
                    modus = 'demo'
                else:
                    # Nutzer 21.10.2026: gemalt/Grafik nur, wenn es keinen echten Screenshot gibt. Der passende
                    # Absatz der offiziellen Quellseite, gelb markiert (seitenbild.py) - sonst die Erklaergrafik.
                    import seitenbild
                    namen = f"{t.get('werkzeug') or ''} {str(s.get('thema') or '').split(':')[0]}"
                    seite_bild, seite_q = seitenbild.aufnehmen(t.get('quelle_url'), t['text'],
                                                               aus / f'seite_{i:02d}.jpg', benutzte_abschnitte,
                                                               namen=namen)
                    fest = True
                    if seite_bild and motiv_ok(seite_bild):
                        modus = 'seite'
                        print(f'Einstellung {i}: Screenshot der Quellseite ({seite_q["abschnitt"][:60]})')
                    elif nur_textkarte(t, shot):
                        # Nutzer 09.11.2026 ("Ja"): Satz ohne eigenen Absatz -> erst Absatz zum ganzen Sprechabschnitt,
                        # dann Seitenkopf mit Produktname, erst danach die gemalte Szene (seitenbild.ersatz)
                        seite_bild, seite_q, wie = seitenbild.ersatz(t.get('quelle_url'), t['text'],
                                                                     shot.get('phase_text', ''),
                                                                     aus / f'seite_{i:02d}.jpg', benutzte_abschnitte,
                                                                     namen)
                        if seite_bild and motiv_ok(seite_bild):
                            modus = 'seite'
                            print(f'Einstellung {i}: Screenshot der Quellseite ({wie}: {seite_q["abschnitt"][:60]})')
                        else:
                            modus, textkarte_rueckfall = 'illustration', True
                            print(f'Einstellung {i}: Erklaergrafik waere nur Text - gemalte Szene')
                    elif grafik_wiederholt(t, shot) and erklaergrafik_zahlen(t):
                        # 07.11.2026 (Gemini 4 Carbon): Preis-Saetze mit Betraegen bekamen 10x dieselbe
                        # "LLM BILL"-Grafik - die gesprochenen Betraege als Zahlenkachel sind je Satz anders.
                        t, modus = dict(t, grafik_typ='erklaerung', grafik_art='zahlen'), 'grafik'
                        print(f'Einstellung {i}: dieselbe Erklaergrafik gab es schon - Zahlenkachel')
                    elif grafik_wiederholt(t, shot):
                        modus, textkarte_rueckfall = 'illustration', True
                        print(f'Einstellung {i}: dieselbe Erklaergrafik gab es schon - gemalte Szene')
                    else:
                        t, modus = dict(t, grafik_typ='erklaerung'), 'grafik'
                        grafik_merken(t, shot)
            foto, fq = ((seite_bild, seite_q) if modus == 'seite' else
                        (None, None) if karte or modus in ('stock', 'illustration', 'demo', 'figur', 'grafik', 'asset')
                        else foto_fuer(s.get('bilder') or [], t['text'] + ' Visual: ' + t.get('szene', ''), benutzte_fotos))
            if modus == 'demo' and re.match(r'https?://(github\.com|huggingface\.co)/', t.get('quelle_url') or ''):
                import erklaergrafik
                if erklaergrafik.symbol(t['text']) != 'diagramm':
                    # GEMESSEN 15.10.2026 (Lauf 38721176659): Fuer Saetze ueber API-Schluessel, Token-Kosten,
                    # Datenquellen nahm die Bildauswahl lieber irgendeinen Screenshot (News, Node-Editor) -
                    # 6 Ablehnungen. Dieselben Saetze bestanden als Erklaergrafik mit 8-10/10. Feste Weiche.
                    print(f'Einstellung {i}: Satz ueber Schluessel/Kosten/Daten/Download - Erklaergrafik')
                    t, modus, fest, weiche = dict(t, grafik_typ='erklaerung'), 'grafik', True, True
            if modus == 'demo':
                demo, fq = demo_fuer(t.get('quelle_url'), t['text'] + ' Visual: ' + t.get('szene', ''),
                                    benutzte_demos, t.get('demo_url'))
                if demo and motiv_ok(demo):
                    foto = demo
                    benutzte_demos.add(fq['datei'])
                else:
                    # GEMESSEN 08.10.2026 (Lauf 37774195592): Kritik verlangte echte Software-
                    # Aufnahmen, die Korrektur plante 'demo' - das Repo hatte keine Beispielbilder,
                    # der Bau brach ab. Dann die echte Quellseite als Karte zeigen (authentisch).
                    karte = karte_fuer(t.get('quelle_url'))
                    # GEMESSEN 10.10.2026 (Pilot 38060628587): 'demo' in drei Einstellungen hintereinander
                    # -> dreimal DIESELBE Quellseiten-Karte, 3x „Gleiches Motiv zu lange gehalten".
                    werkzeug_quelle = bool(re.match(r'https?://(github\.com|huggingface\.co)/', t.get('quelle_url') or ''))
                    if karte and (bildplan.material_id(karte) in {vorherige_id, *benutzte_materialien} or not motiv_ok(karte)):
                        karte = None
                        # Nutzerentscheidung 15.10.2026 (wortgenaue Bilder): fuer Werkzeug-Saetze ohne
                        # passenden Screenshot eine Erklaergrafik mit den gesprochenen Begriffen statt
                        # einer gemalten Laptop-Szene (Lauf 38711622156: 2-4/10 beim Pruefer).
                        if werkzeug_quelle:
                            print(f'Einstellung {i}: kein Tool-Beispielbild - Erklaergrafik zum Satz')
                            t, modus = dict(t, grafik_typ='erklaerung'), 'grafik'
                        else:
                            print(f'Einstellung {i}: kein Tool-Beispielbild, Quellseite schon davor - gemalte Szene')
                            modus = 'illustration'
                    elif karte:
                        print(f'Einstellung {i}: kein Tool-Beispielbild - echte Quellseite als Karte')
                    else:
                        # Preis-/Herstellerseite statt GitHub (Themen mit festen Quellen, 09.10.2026):
                        # keine Karte moeglich - gemalte Szene statt Abbruch des ganzen Baus.
                        print(f'Einstellung {i}: weder Beispielbild noch Karte - gemalte Szene')
                        modus = 'illustration'
            # GEMESSEN 07.11.2026 (KI-Langvideo 42373492410): 14x "dieselbe Erklaergrafik gab es schon - gemalte
            # Szene", direkt danach machte diese Regel wieder dieselbe "LLM BILL"-Grafik daraus (rund 10x im Video).
            if modus == 'illustration' and kanalprofil(s).get('gemalt_nur_rand') and 0 < i < len(shots) - 1 \
                    and not nur_textkarte(t, shot) and not grafik_wiederholt(t, shot):
                print(f'Einstellung {i}: Kanal malt nur Anfang/Aufruf - Erklaergrafik zum Satz')
                t, modus = dict(t, grafik_typ='erklaerung'), 'grafik'
                grafik_merken(t, shot)
            # GEMELDET: „wirkt langweilig und eiskalt" - Illustrationen im Spiel-Plakat-Stil
            # (fabrik/illustration.py): die Kanalfigur im Einstieg und am Schluss; sonst eine
            # Szene nur dort, wo kein echtes Foto passt - echte Fotos bleiben fuer Fakten.
            # Spart nebenbei die Pixabay-Suche samt KI-Clipwahl.
            ill = None
            gemalt = False  # frisch gemalte Szene (nur darauf kommt eine Zahlenebene)
            asset_clip = None  # 12.11.2026: Drehclip eines 3D-Bibliotheksmotivs (bibliothek.clip)
            letzt = i == len(shots) - 1 and not t.get('platz')
            if modus == 'asset':
                import bibliothek
                ill = bibliothek.bild(t.get('asset'), s.get('kanal'))
                asset_clip = bibliothek.clip(t.get('asset'), s.get('kanal')) if i in dreh else None
                eintrag=next((b for b in bibliothek.katalog() if b['id']==t['asset']),{})
                ausschnitt=eintrag.get('ausschnitt')
                if ausschnitt is not None:
                    with Image.open(ill) as original:
                        if not isinstance(ausschnitt,list) or len(ausschnitt)!=4 \
                                or any(type(v) is not int for v in ausschnitt) \
                                or not 0<=ausschnitt[0]<ausschnitt[2]<=original.width \
                                or not 0<=ausschnitt[1]<ausschnitt[3]<=original.height:
                            raise ValueError('Ungueltiger redaktioneller Assetausschnitt')
                        ansicht=aus/f'asset_{i:02d}_ausschnitt.jpg'
                        bild_rgb(original.crop(tuple(ausschnitt))).save(ansicht,'JPEG',quality=95)
                    ill=ansicht
                quellen.append({'quelle': eintrag.get('quelle','Illustration'),
                                'seite': eintrag.get('source_url','Eigene sichtgepruefte KI-Illustration (built-in image_gen)'),
                                'hinweis':eintrag.get('hinweis',''),
                                'ausschnitt':ausschnitt,
                                'asset': t['asset'], 'sha256': bildplan.material_id(ill)})
            if modus == 'grafik':
                if t.get('grafik_typ') == 'bigarrow' and 'https://github.com/franzenzenhofer/big-arrow-on-the-screen' in s.get('quellen',[]):
                    import bigarrow_bildfolge
                    ill=bigarrow_bildfolge.grafik(aus/f'ill_{i:02d}.jpg',t.get('grafik_variante'))
                    quellen.append({'quelle':'Dokumentationsgrafik','seite':bigarrow_bildfolge.SOURCE,
                                    'nennung':'Illustrated documented commands, not our own Mac test'})
                elif t.get('grafik_typ') == 'docling' and 'https://github.com/docling-project/docling' in s.get('quellen', []):
                    import docling_bildfolge
                    ill = docling_bildfolge.grafik(aus / f'ill_{i:02d}.jpg', t.get('grafik_variante'))
                    quellen.append({'quelle': 'Dokumentationsgrafik', 'seite': docling_bildfolge.SOURCE,
                                    'nennung': 'Illustrated Docling documentation workflow, not our measured tool output'})
                elif t.get('grafik_typ') == 'erklaerung':
                    import erklaergrafik
                    ill = erklaergrafik.grafik(aus / f'ill_{i:02d}.jpg', t['text'], t.get('motiv', ''),
                                               s.get('thema') or t.get('werkzeug') or '',
                                               shot.get('phase_text', ''), art=t.get('grafik_art'), quer=B > H)
                    quellen.append({'quelle': 'Erklaergrafik', 'seite': t.get('quelle_url', ''),
                                    'nennung': 'Explainer graphic of the narrated statement, not a screenshot or measurement'})
                elif s.get('thema') == 'Nintendo: The Problem with Durable Cards':
                    import infografik
                    ill = infografik.karten(aus / f'ill_{i:02d}.jpg', t.get('grafik_variante', 0), B, H)
                    quellen.append({'quelle': 'Illustration', 'seite': 'Eigene redaktionelle Vergleichsgrafik, keine historische Aufnahme'})
                else:
                    raise ValueError('Vergleichsgrafik passt nicht zur belegten Geschichte/Projektquelle')
            if modus == 'figur':
                import illustration
                ill = illustration.FIGUREN / f'{kanal_slug}.jpg'
                if not ill.is_file():
                    raise ValueError('Keine vorhandene originale Kanalfigur')
                quellen.append({'quelle': 'Illustration', 'seite': 'Originale Kanalfigur: vorhandenes Referenzbild'})
            # Nutzer 31.10.2026: Tierlist-Format (Pilot KI, 1x/Woche). Erste Einstellung eines Rangabschnitts
            # ("C tier: ...") zeigt die Tafel; weitere Einstellungen der Phase behalten ihren Beleg (Quellseite).
            if phasenstart and H > B and not ill and tierlist.stufe(t['text']) and tierlist.THEMA.search(
                    str(s.get('thema') or '')):
                ill = tierlist.bild(aus / f'ill_{i:02d}.jpg', tierlist.stand(s['teile'], shot['phase']),
                                    tierlist.stufe(t['text']), str(s.get('thema') or '').split(':')[-1].strip())
                karte = foto = None
                quellen.append({'quelle': 'Erklaergrafik', 'seite': t.get('quelle_url', ''),
                                'nennung': 'Tier list of the narrated ranking, not a measurement'})
                print(f"Einstellung {i}: Tierlist-Tafel ({tierlist.stufe(t['text'])})")
            if ill and not motiv_ok(ill):
                print(f'Einstellung {i}: Motiv schon verwendet - neue Illustration erforderlich')
                ill, modus = None, 'illustration'
            if foto and not motiv_ok(foto):
                foto, fq, modus = None, None, 'illustration'
            if letzt and not ill and not karte and not foto and modus in ('auto', 'illustration', 'foto'):
                # GEMESSEN 16.10.2026 (Business 38873412464, KI 38888929052): der gemalte Aufruf scheiterte in
                # jedem Versuch 2-4x (Cloudflare "flagged", gemalte Schrift "Like/Share/Save", einmal ein
                # bewaffneter Soldat) und endete trotzdem beim Figur-Original oder einem Nachbarbild.
                # Kanalfigur + gesprochener Aufruf in der Sprechblase: kein Bildmodell, keine Pruefanfrage.
                import erklaergrafik
                import illustration
                figur = illustration.FIGUREN / f'{kanal_slug}.jpg'
                if figur.is_file():
                    # Kopf: Firmenname statt Arbeitstitel - Enron 17.10.2026 zeigte das deutsche Thema
                    # "ENRON: AUFSTIEG UND ZUSAMMENBRUCH" im englischen Video.
                    import texte
                    punkte = []
                    if kanalprofil(s).get('nur_quellen') and H > B:
                        # Nutzer 30.10.2026: Spickzettel zum Abfotografieren beim "save"-Aufruf (Werkzeug-Kanaele)
                        import spickzettel
                        try:
                            punkte = spickzettel.zeilen(s, aus / 'spickzettel.json')
                        except Exception as e:  # Kuer - dann das bisherige Schlussbild
                            print('Spickzettel nicht moeglich:', type(e).__name__, str(e)[:120])
                    if len(punkte) >= 2:
                        ill = spickzettel.bild(aus / f'ill_{i:02d}.jpg', figur,
                                               t.get('werkzeug') or kopf_firma or s.get('thema') or '', punkte,
                                               spickzettel.quelle(s), texte.kommentar_frage(s, kurz=True))
                        quellen.append({'quelle': 'Illustration', 'seite': 'Originale Kanalfigur mit Spickzettel '
                                        '(Kurzfassung des gesprochenen Textes)'})
                        print(f'Einstellung {i}: Aufruf mit Spickzettel ({len(punkte)} Zeilen)')
                    else:
                        ill = erklaergrafik.figur_frage(aus / f'ill_{i:02d}.jpg', figur, texte.ohne_schluss(t['text'], s),
                                                        kopf_firma or t.get('werkzeug') or s.get('thema') or '',
                                                        texte.kommentar_frage(s, kurz=True))
                        quellen.append({'quelle': 'Illustration', 'seite': 'Originale Kanalfigur mit gesprochenem Aufruf'})
                        print(f'Einstellung {i}: Aufruf mit Kanalfigur und Sprechblase (ohne Bildmodell)')
            archiv_video = clip_note = None
            # Nutzerentscheidung 29.10.2026: allgemeine Szenen als Clip (Archiv bis 1975, Pixabay ab 1995), gemalt
            # Nutzer 31.10.2026: Zeichentrick-/Comedy-Clips in Shorts UND Langvideos beider Kanaele (witzclips, an
            # ausser ausdruecklich false). Vorher nur Hochformat (H > B) - Langvideos hatten nie einen Clip.
            witz_an = kanalprofil(s).get('witzclips', True) is not False
            clips_an = kanalprofil(s).get('archivclips') or kanalprofil(s).get('stockclips') or witz_an
            w_max = witz_max(len(shots), H > B)
            witz = witz_an and witz_zahl < w_max and witz_versuche < WITZ_VERSUCHE * w_max // WITZ_MAX \
                and not WITZ_TECHNIK.search(f"{t['text']} {t.get('suche', '')}")
            # GEMESSEN 31.10.2026 (KI-Short 41221559923, 0 Witz-Clips): im KI-Kanal hat fast jede Einstellung schon
            # eine Erklaergrafik (vorher: nur Einstellungen ohne Bild) - der einzige freie Platz war ein Menue-Schritt
            # ("about menu"), alle 4 Versuche dort, Noten 1-3. Jetzt darf ein Witz-Clip eine allgemeine
            # Erklaergrafik ersetzen; die feste Weiche (Schluessel/Kosten/Daten) und Quellseiten bleiben.
            erklaer = witz and modus == 'grafik' and t.get('grafik_typ') == 'erklaerung' and not weiche \
                and bool(ill) and bool(quellen) and quellen[-1].get('quelle') == 'Erklaergrafik'
            if clips_an and (erklaer or modus in ('auto', 'illustration', 'foto') and not ill) \
                    and not karte and not foto and 0 < i < len(shots) - 1 and i not in zahl_slots \
                    and archiv_zahl < clip_max(len(shots), H > B) and i - archiv_letzt >= 2 and dauer >= 2.0 \
                    and not texte.AUFRUF.search(t['text']):  # 29.10.: Pixabay-Clip lag auf dem Like-Aufruf
                witz_versuche += witz
                grafik = ill
                try:
                    archiv_video, ill, q_clip = archivclip.fuer_einstellung(
                        t['text'], t.get('szene', ''), t.get('suche', ''), dauer, aus / f'clip_{i:02d}',
                        archiv=bool(kanalprofil(s).get('archivclips')) and not erklaer,
                        ohne_epoche=bool(kanalprofil(s).get('stockclips')) and not erklaer,
                        # GEMESSEN 30.10.2026: 7 von 8 eingebauten Pixabay-Clips fielen beim Schlusspruefer mit 2-3/10
                        # durch (Kongo Gumi, ServiceNow) - Nutzer: Business ohne Pixabay, Archivclips bleiben.
                        pixabay=(lambda suche, zusatz='': clip_fuer(suche, schon, dauer, t['text'] + zusatz))
                        if stock_erlaubt and not erklaer else None, benutzt=archiv_benutzt,
                        geschichte=archiv_jahr, witz=witz)
                    if archiv_video and erklaer:
                        quellen.pop()  # die ersetzte Erklaergrafik
                    elif erklaer:
                        ill = grafik
                    if archiv_video:
                        archiv_zahl, archiv_letzt = archiv_zahl + 1, i
                        witz_zahl += q_clip.get('art') == 'witz'
                        quellen.append(q_clip)
                        # Nutzer 30.10.2026 (Mittelweg): die Archivauswahl hat dieses Standbild schon mit dem Satz
                        # verglichen (>= 7/10) - der Schlusspruefer urteilt darueber nicht ein zweites Mal.
                        clip_note = q_clip.get('note')
                        print(f"Einstellung {i}: Clip ({q_clip['quelle']}) gemalt")
                except Exception as e:  # Clips sind Kuer - dann wie bisher gemalt
                    print(f'Einstellung {i}: Clip nicht moeglich ({type(e).__name__}) - gemalte Szene')
                    archiv_video, ill = None, grafik if erklaer else None
            if kanalprofil(s).get('bildstil') == 'illustration' and modus in ('auto', 'illustration', 'foto') \
                    and not karte and not foto and not ill and 0 < i and not letzt:
                pf, pq = gruender_portraet(s, t['text'], benutzte_fotos, aus / f'portraet_{i:02d}.jpg')
                if pf and motiv_ok(pf):
                    foto, fq = pf, pq
                    print(f'Einstellung {i}: echtes Portraet mit Malfilter ({pq.get("seite", "")[-60:]})')
            if os.environ.get('CLOUDFLARE_AI_TOKEN') and modus in ('auto', 'illustration', 'foto') \
                    and not karte and not foto and not ill:
                import illustration
                szene = szene_auftrag(t, i, letzt, modus, archiv_jahr)
                ill = vorab_holen(vorab, i, szene, aus / f'ill_{i:02d}.jpg')
                if ill is None:
                    ill = illustration_mit_ausweg(szene, aus / f'ill_{i:02d}.jpg', kanal_slug,
                                                  t.get('figur', i == 0 or letzt), i == 0 or letzt,
                                                  dramaturgie.videoformat(s), szene_zuerst=not letzt,
                                                  satz='' if letzt else t['text'])
                ill = ill or None  # False: Vorab schon gescheitert -> Rettungsweg unten
                if i == 0 and ill and H > B:
                    # GEMESSEN 30.10.2026 (Adidas 41048229773): das als Gefuehls-Gesicht bestellte Hookbild fiel in
                    # jeder Runde mit 3-4/10 durch ("zeigt keine Schuhe") - nur der Rettungsweg war als
                    # Reaktionsbild markiert. Gleiche Bestellung, gleicher Massstab: Gefuehl zum gesprochenen Hook.
                    reaktion_bilder.add(i)
                if not ill and not illustration.KONTINGENT_LEER.exists():
                    # GEMESSEN 09.10.2026 (Langvideo Netflix, 94 Einstellungen): 3 Bauabbrueche, weil
                    # Bilder scheiterten - meist Cloudflare „output flagged" (Zufall) oder Figur-Pose.
                    # Bisher rettete nur der falsch zurueckgesetzte Ersatzzaehler das Video. Jetzt ein
                    # letzter Versuch mit vereinfachter Szene ohne Kanalfigur, bevor ein Ersatzbild kommt.
                    # Ohne die Original-Szene: die verlangte oft Schrift (Preistafel, Geldscheine) - genau
                    # daran scheiterten die ersten Versuche (Pilot 37972418814).
                    # Keine Gegenstaende aufzaehlen, die NICHT im Bild sein sollen (10.10.2026: genau die
                    # wurden gemalt); Schrifttraeger aus den Suchwoertern entfernen.
                    # GEMESSEN 16.10.2026 (Lauf 38888929052): "no close-up faces" im Auftrag erzeugte zweimal genau
                    # eine Nahaufnahme. Nur positiv beschreiben, was zu sehen sein soll.
                    motiv = (prompts.rueckfall_motiv(t.get('suche') or t.get('motiv') or '',
                                                     s['teile'][shot['phase']].get('suche', ''))
                             or 'a person at work in a warm room')
                    einfach = ('One clear subject in a calm, simple painted composition, wide shot from a '
                               'distance showing the whole figure and the room, plain unmarked surfaces: ' + motiv)
                    pruef_motiv = motiv
                    if i == 0 and H > B:
                        # GEMESSEN 29.10.2026 (KI 40917784096, Claude MCP): alle 5 Hook-Versuche fielen an Haenden
                        # (Tablet, Laptop, Telefon: "three visible hands"); die ruhige Totale zeigte wieder Haende
                        # und ist kein Hook. Ersatz war die Kanalfigur mit Sprechblase = dasselbe Bild wie der
                        # Schluss (2/10). Jetzt ein Gesicht mit Gefuehl, Kopf und Schultern fuellen das Bild.
                        einfach = ('Head-and-shoulders close-up portrait, the face fills the frame and shows a strong '
                                   'readable emotion (shock, frustration or relief) at this exact moment: '
                                   + t['text'][:140] + ' Bright high-contrast painted light.')
                        pruef_motiv = f"a person whose face visibly reacts with strong emotion to: {t['text'][:140]}"
                    # GEMESSEN 17.10.2026 (Langvideo Coca-Cola, Lauf 39040006644): 10 Rettungsbilder fielen nur am
                    # Bildaufbau durch ("medium shot instead of a wide shot", "several people instead of one
                    # subject", "outdoors instead of the room"). Die Aufbau-Hinweise sind Malhilfe, kein Inhalt:
                    # geprueft wird das Motiv (plus alle festen Regeln: Schrift, Haende, Epoche).
                    ill = illustration_mit_ausweg(einfach, aus / f'ill_{i:02d}.jpg', kanal_slug, False, False,
                                                  dramaturgie.videoformat(s), pruef_szene=pruef_motiv)
                    if ill:
                        zeiten['bilder_vereinfacht'] = zeiten.get('bilder_vereinfacht', 0) + 1
                        print(f'Einstellung {i}: vereinfachte Szene bestanden')
                        if i == 0 and H > B:
                            reaktion_bilder.add(i)  # Schlusspruefer: Gefuehl zum Hook, nicht Themenbild
                    else:
                        print(f'Einstellung {i}: auch vereinfachte Szene nicht bestanden')
                if ill:
                    karte, foto, gemalt = None, None, True
                    quellen.append({'quelle': 'Illustration', 'seite': 'KI-generiert (Cloudflare Workers AI, FLUX)'})
            if textkarte_rueckfall and not (karte or foto or ill):
                # GEMESSEN 29.10.2026 (KI 40949553360): "Step one: set limits" und "Constraints can also say what not
                # to do" - gemalt scheiterte (FLUX malte "SET LIMIDS"), danach kamen Zufallsclips (unscharfer Wald 1/10,
                # rote "WHO? WHAT?"-Schrift 2/10). Die Erklaergrafik zum Satz ist besser als ein fremder Clip.
                import erklaergrafik
                # 07.11.2026: eine schon gezeigte feste Grafik nicht als Rueckfall wiederholen - Betraege als Kachel
                wdh = grafik_wiederholt(t, shot)
                g = (None if wdh and not erklaergrafik_zahlen(t) else
                     erklaergrafik.grafik(aus / f'ill_{i:02d}.jpg', t['text'], t.get('motiv', ''),
                                          s.get('thema') or t.get('werkzeug') or '', shot.get('phase_text', ''),
                                          art='zahlen' if wdh else None, quer=B > H))
                if g and motiv_ok(g):
                    ill = g
                    quellen.append({'quelle': 'Erklaergrafik', 'seite': t.get('quelle_url', ''),
                                    'nennung': 'Explainer graphic of the narrated statement, not a screenshot or measurement'})
                    print(f'Einstellung {i}: gemalte Szene gescheitert - Erklaergrafik zum Satz statt Zufallsclip')
            # GEMESSEN: Im Kartenvideo holte der Schluss einen fremden Clip
            # (halber „Subscribe"-Knopf) - dort gilt jetzt derselbe Hintergrund.
            clip, quelle = ((None, None) if karte or foto or ill or (kartenvideo and modus == 'auto') or not stock_erlaubt else
                            clip_fuer(t.get('suche') or s.get('suche'), schon, dauer,
                                      t['text'] + ' Visual: ' + t.get('szene', '')))
            material = ill or foto or karte or clip
            if material and not motiv_ok(material):
                material = ill = foto = karte = clip = None
            if not material and kanalprofil(s).get('bildstil') == 'illustration':
                # 05.11.2026: gemalte Szene gescheitert -> echtes Produktfoto, gemalt (Nutzerfreigabe, siehe produkt_foto)
                pf, pq = produkt_foto(s, t['text'] + ' Visual: ' + t.get('szene', ''), benutzte_fotos,
                                      aus / f'produktfoto_{i:02d}.jpg')
                if pf and motiv_ok(pf):
                    foto, fq, material = pf, pq, pf
                    print(f'Einstellung {i}: gemalte Szene gescheitert - echtes Foto mit Malfilter ({pq.get("seite", "")[-60:]})')
            if not material and i == 0 and kanalprofil(s).get('gemalt_nur_rand'):
                # GEMESSEN 16.10.2026 (Lauf 38888929052): Einstieg scheiterte 5x, Ersatz war die Grafik von
                # Einstellung 1 doppelt (6/10). Kanalfigur + woertliche Frage in der Sprechblase, kostenlos.
                import erklaergrafik
                import illustration
                figur = illustration.FIGUREN / f'{kanal_slug}.jpg'
                if figur.is_file():
                    ill = material = erklaergrafik.figur_frage(aus / f'ill_{i:02d}.jpg', figur, t['text'],
                                                               s.get('thema') or t.get('werkzeug') or '')
                    quellen.append({'quelle': 'Illustration', 'seite': 'Originale Kanalfigur mit gesprochenem Satz'})
                    print(f'Einstellung {i}: Kanalfigur mit Sprechblase statt doppelter Nachbargrafik')
            if not material and B < H:
                # GEMESSEN 17.10.2026 (Business Enron, Lauf 39017190861): "$101 billion in 2000 revenue" und
                # "about 20,600 employees" bestanden nie (gemalte Ziffern sind verboten) und wurden zu Nachbarbildern
                # - 13 Einstellungen, nur 9 Motive. Nutzer: "nur wenn es Sinn macht, sonst andere Motive".
                # Gesprochene Zahlen als Zahlenkachel sind ein neues, woertlich passendes Motiv, kostenlos.
                import erklaergrafik
                if erklaergrafik.zahlen(t['text']):
                    kachel = erklaergrafik.grafik(aus / f'ill_{i:02d}.jpg', t['text'], '',
                                                  kopf_firma or t.get('werkzeug') or s.get('thema') or '', art='zahlen')
                    if motiv_ok(kachel):
                        ill = material = kachel
                        quellen.append({'quelle': 'Erklaergrafik', 'seite': 'Gesprochene Zahlen als Kachel'})
                        print(f'Einstellung {i}: Zahlenkachel statt doppeltem Nachbarbild')
            if not material and bildvision.AUSFAELLE > ausfall0:
                # GEMESSEN 06.11.2026 (Ford-Langvideo 42255331749): Pruefung ausgefallen (Gemini-Tageskontingent,
                # Groq-Vision 429/503) ist keine Ablehnung - Ersatzbilder fuellten 13 Einstellungen mit denselben
                # zwei Nachbarn, Video 2/10, 2,5 Std. Budget. Jetzt Anbieterpause (Code 4): fertige Einstellungen
                # bleiben im Teilbau, der naechste Lauf macht dort weiter.
                from skript import AnbieterNichtVerfuegbar
                raise AnbieterNichtVerfuegbar(f'Einstellung {i}: Bildpruefung nicht verfuegbar (Gemini-Kontingent '
                                              'und Groq-Vision) - kein Video aus Ersatzbildern')
            if not material and bild_ersatz < ersatz_max:
                # GEMESSEN 08.10.2026 (Lauf 37753715598): eine einzige Einstellung ohne
                # bestandenes Bild kippte das ganze Video (3x). Hoechstens zweimal ein schon
                # GEPRUEFTES Bild des naechsten Abschnitts - kein beliebiger Hintergrund wie
                # beim abgelehnten Nintendo-Short (27 s Kerzen).
                # GEMESSEN 08.10.2026 (Lauf 37760482364, Business): Einstellung 15 UND 16
                # bekamen beide ill_13 -> 'Gleiches Motiv zu lange gehalten', Video gesperrt.
                # Nie das Bild der direkt vorherigen Einstellung wiederholen.
                ersatz = nachbar_bild(aus, i, vorherige_id, gesperrt)
                if not ersatz and t.get('quelle_url'):
                    # GEMESSEN 08.10.2026 (Lauf 37784030675): Einstellung 1 hatte noch keine
                    # gepruefte Nachbar-Illustration. Echte Quellseite (GitHub/HF) statt Abbruch.
                    karte = karte_fuer(t.get('quelle_url'))
                    if karte and bildplan.material_id(karte) != vorherige_id and motiv_ok(karte):
                        material = karte
                        bild_ersatz += 1
                        print(f'Einstellung {i}: kein Bild bestanden - echte Quellseite als Karte')
                if ersatz:
                    ill = material = ersatz
                    bild_ersatz += 1
                    print(f'Einstellung {i}: kein Bild bestanden - gepruefte Nachbar-Illustration {ill.name}')
                figur = None if material or ersatz else illustration_figur(kanal_slug)
                if figur and bildplan.material_id(figur) != vorherige_id and motiv_ok(figur):
                    # GEMESSEN 08.10.2026 (Pilot 37831023275): Einstellung 1 hatte nur ill_00 als
                    # Nachbarn - und das ist das Bild davor. Freigegebene Kanalfigur statt Abbruch.
                    ill = material = figur
                    bild_ersatz += 1
                    quellen.append({'quelle': 'Illustration', 'seite': 'Originale Kanalfigur: vorhandenes Referenzbild'})
                    print(f'Einstellung {i}: kein Bild bestanden - Originalbild der Kanalfigur')
            if not material and B < H:
                # GEMESSEN 10.10.2026 (Tageslauf 38037738527): AI-Short 5x an Einstellung 1 gescheitert -
                # davor nur das Figurbild, also weder Nachbar- noch Figur-Ersatz erlaubt. Letzte Rettung:
                # eine noch ungenutzte, vom Nutzer sichtgepruefte Bibliotheks-Illustration des Kanals
                # (keine Wiederholung, keine Schrift). Nur Shorts: die Bibliothek ist Hochformat.
                buch = bibliothek_ersatz(s.get('kanal'), vorherige_id, benutzte_bibliothek, gesperrt,
                                         ' '.join([str(s.get('thema', ''))] + [x['text'] for x in s['teile']]))
                if buch:
                    ill = material = buch
                    quellen.append({'quelle': 'Illustration',
                                    'seite': 'Eigene sichtgepruefte KI-Illustration (Bibliothek, Notfall-Ersatz)'})
                    print(f'Einstellung {i}: kein Bild bestanden - Bibliotheks-Illustration {buch.name}')
            if not material:
                ersatz = toleranz_ersatz(aus, i, vorherige_id, bildablauf, lambda p: motivbudget.erlaubt(
                    bildplan.material_id(p), benutzte_materialien, verbleibend, bildablauf['motive_min'] - 1))
                if ersatz:
                    ill = material = ersatz
                    print(f'Einstellung {i}: kein Bild bestanden - einmalige Ausnahme, gepruefte '
                          f'Nachbar-Illustration {ersatz.name} (ein Motiv weniger als verlangt)')
            if not material:
                raise ValueError(f'Phase {shot["phase"]}, Einstellung {i}: kein passendes Hauptbild; kein Hintergrundersatz')
            if gemalt and material is ill and i in zahl_slots:
                zahl, wort = zahl_slots[i]
                ill = material = erklaergrafik.zahl_auf_szene(ill, aus / f'ill_{i:02d}_zahl.jpg', zahl, wort)
                print(f'Einstellung {i}: Zahlenmoment {zahl} {wort} ueber der gemalten Szene')
            material_hash = bildplan.material_id(material)
            benutzte_materialien.add(material_hash)
            vorher_id_merk, vorherige_id = vorherige_id, material_hash
            material_art = 'illustration' if ill else 'foto' if foto else 'karte' if karte else 'clip'
            # GEMELDET 10.10.2026: Business - Firmenname gross oben im ganzen Video, Logo am Anfang.
            werkzeug = str(t.get('werkzeug') or kopf_firma).strip()
            if werkzeug and not t.get('werkzeug'):
                t = dict(t, werkzeug=werkzeug)
            logo = None
            neu = bool(werkzeug) and werkzeug != letztes_werkzeug and i > 0
            # 29.10. (Rolls-Royce): die Logo-Tafel lag auf der Zahl "9,000" - Logo dann eine Einstellung spaeter
            if neu and i not in zahl_slots:  # neuer Abschnitt: Logo (nicht auf dem Titelbild)
                if werkzeug not in logos:
                    import vorschaubild
                    logos[werkzeug] = vorschaubild.werkzeug_logo(werkzeug, t.get('quelle_url') or '')
                logo = logos[werkzeug]
            if i > 0 and not (neu and i in zahl_slots):
                letztes_werkzeug = werkzeug or letztes_werkzeug
            bild_fuer(t, s['titel'], i, len(shots), durchsichtig=not karte,
                     karte=karte, akzent=akzent_farbe(s), logo=logo).save(ebene)
            # GEMELDET 08.10.2026: Nutzer will das Wort 'ILLUSTRATION' im Bild nicht ("ganz
            # entfernen"). KI-Kennzeichnung bleibt: Plattform-Einstellung (containsSyntheticMedia)
            # und Beschreibung 'Illustrations are AI-generated.' (freigabe.py).
            # GEMELDET 10.10.2026 (Pilot 38070382003, TaxHacker): „vor jedem Motiv steht Model Cars
            # example" - eine feste Beschriftung fuer 'demo' ueberlagerte den Tool-Namen oben und war
            # falsch (App-Screenshots, keine Model Card). Keine Zusatzbeschriftung mehr.
            # GEMELDET 09.10.2026 (Netflix-Langvideo): „Die meisten Bilder sind zu klein, die Haelfte
            # des Bildschirms leer“ - jede Illustration lag links in 1240x620 auf einem FREMDEN
            # unscharfen Hintergrundclip. Nutzerwunsch: das Motiv gross zeigen, dahinter DASSELBE Bild
            # verschwommen (wie in den ersten Videos). Short: weiter Vollbild mit Zoom.
            lebend = None
            if ill and i == 0 and H > B:
                # GEMESSEN 28.10.2026 (TikTok-Analyse): die meisten wischten bei 0:01-0:02 weg. Das erste Bild war
                # ein verschwommener Hintergrund, die Karte glitt erst nach 0,35 s herein. Hook-Bild darum ab dem
                # ersten Frame im Vollbild, heller, kraeftiger und mit deutlicherer Fahrt (Parallax, wenn moeglich).
                lv = asset_clip or (parallax.video(ill, Image.open(ill).size, dauer, FPS, aus / f'lebend_{i:02d}.mp4')
                                    if gemalt and i not in zahl_slots else None)
                n = max(1, int(dauer * FPS))
                filt = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,fps={FPS},'
                        f'eq=contrast=1.12:brightness=0.03:saturation=1.2,'
                        f"zoompan=z='" + HOOK_ZOOM.format(n=n) + f"':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                        f':d=1:s={B}x{H}:fps={FPS}[v];[v][1:v]overlay=0:0,format=yuv420p')
                ein = (['-i', str(lv)] if lv else ['-loop', '1', '-framerate', str(FPS), '-i', str(ill)]) \
                    + ['-loop', '1', '-framerate', str(FPS), '-i', str(ebene)]
                kpfad = aus / f'karte_{i:02d}.png'
                karten_ebene(ill, kasten='gross').save(kpfad)  # nur fuer den Rueckfall auf die Karte
                lebend = 'hook-vollbild'
                print('Einstellung 0: Hook-Bild im Vollbild' + (' mit Parallax' if lv else ''))
            elif ill and asset_clip:
                # Nutzer 12.11.2026: "von Anfang an Vollbild, damit man das Reinzoomen besser sieht" - das 3D-Motiv
                # dreht und faehrt im ganzen Bild (Fahrt steckt im Clip); laengere Einstellung haelt das letzte Bild.
                filt = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,fps={FPS},'
                        f'tpad=stop_mode=clone:stop_duration=30[v];[v][1:v]overlay=0:0,format=yuv420p')
                ein = ['-i', str(asset_clip), '-loop', '1', '-framerate', str(FPS), '-i', str(ebene)]
                kpfad = aus / f'karte_{i:02d}.png'
                karten_ebene(ill, kasten='gross').save(kpfad)  # nur fuer den Rueckfall auf die Karte
                lebend = '3d-vollbild'
                print(f'Einstellung {i}: 3D-Motiv im Vollbild ({Path(asset_clip).name})')
            elif ill:  # GEMELDET 10.10.2026: auch im Short Motiv gross, dahinter dasselbe Bild verschwommen
                kpfad = aus / f'karte_{i:02d}.png'
                karten_ebene(ill, kasten='gross').save(kpfad)
                if archiv_video:  # 29.10.2026: der Archivclip laeuft deckungsgleich auf der Karte
                    groesse = Image.open(ill).size
                    lebend = (archiv_video, ecken_maske(groesse, aus / f'ecken_{i:02d}.png'),
                              karten_platz(groesse, 'gross'))
                # Nutzer 28.10.2026: lebende Bilder - nur gemalte Szenen ohne eingesetzte Zahl (Schrift verzoege)
                elif gemalt and i not in zahl_slots:
                    groesse = Image.open(ill).size
                    lv = parallax.video(ill, groesse, dauer, FPS, aus / f'lebend_{i:02d}.mp4')
                    if lv:
                        lebend = (lv, ecken_maske(groesse, aus / f'ecken_{i:02d}.png'),
                                  karten_platz(groesse, 'gross'))
                        print(f'Einstellung {i}: lebendes Bild (Parallax)')
                ein, filt = karten_filter(ill, ebene, kpfad, zoom=True, lebend=lebend,
                                          fokus=vollbild_fokus(ill, 'gross', dauer))
            elif ill:
                n = max(1, int(dauer * FPS))
                filt = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,'
                        f"fps={FPS},zoompan=z='" + ZOOM.format(n=n) + f"':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                        f':d=1:s={B}x{H}:fps={FPS}[v];[v][1:v]overlay=0:0,format=yuv420p')
                ein = ['-loop', '1', '-framerate', str(FPS), '-i', str(ill), '-i', str(ebene)]
            elif foto:
                quellen.append(fq)
                kpfad = aus / f'karte_{i:02d}.png'
                kasten = 'gross' if B > H else True
                karten_ebene(foto, kasten=kasten).save(kpfad)
                punkt = fokus_punkt(foto, fq, kasten)  # nur Quellseiten-Screenshots haben 'marke'
                if punkt:
                    print(f'Einstellung {i}: Kamerafahrt auf den markierten Absatz')
                ein, filt = karten_filter(foto, ebene, kpfad, zoom=True,
                                          fokus=(*punkt, dauer * FPS * 0.8) if punkt else
                                          vollbild_fokus(foto, kasten, dauer))
            elif karte:
                kpfad = None
                if karte:
                    quellen.append({'quelle': 'Vorschaubild', 'seite': t['quelle_url']})
                    kpfad = aus / f'karte_{i:02d}.png'
                    karten_ebene(karte).save(kpfad)
                ein, filt = karten_filter(karte, ebene, kpfad)
            elif clip:
                quellen.append(quelle)
                filt = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,'
                        f'fps={FPS}[v];[v][1:v]overlay=0:0,format=yuv420p')
                ein = ['-stream_loop', '-1', '-i', str(clip), '-i', str(ebene)]
            else:
                # GEMELDET (KI-Analyse): „Blackscreens", „dunkler leerer
                # Hintergrund mit Text" - passte kein Clip, blieb eine leere
                # Flaeche. Jetzt der bewegte Kanal-Hintergrund.
                raise ValueError('Kein geeignetes Bildmaterial')
            if i == 0:
                ein = tipp_eingabe(ein, ebene, lambda n: bild_fuer(
                    t, s['titel'], i, len(shots), durchsichtig=not karte, karte=karte, akzent=akzent_farbe(s),
                    logo=logo, titel_bis=n), s['titel'], aus)
                ereignisse.append((0.05, 'tippen'))
                ereignisse.append((0.0, 'impact'))  # 28.10.2026: Schlag auf dem ersten Wort
            # GEMELDET (KI-Analyse): „Ablauf ueber 1,5 Minuten exakt gleich",
            # „Praxisbeispiele wuerden es lebendiger machen". Je Platz zwei
            # Stuecke: erst die Karte (2,8 s, Einflug), dann ein Clip, der zeigt,
            # WAS das Werkzeug macht (KI waehlt nach Vorschau) - Karte klein oben.
            if karte and t.get('platz') and dauer > 5.5:
                a = 2.8
                # Erst ein echtes Beispiel von der Modellseite, nur sonst Pixabay
                demo, q_d = demo_fuer(t.get('quelle_url'), t['text'])
                # Echte Bildschirmaufnahme der Modellseite (siehe aufnahme_fuer)
                aufn = aufnahme_fuer(t.get('quelle_url'), dauer - a, aus / f'aufnahme_{i:02d}.mp4')
                if demo or aufn:
                    if demo:
                        quellen.append(q_d)
                    if aufn:
                        quellen.append({'quelle': 'Bildschirmaufnahme', 'seite': t['quelle_url']})
                    st_a, st_b = aus / f'stueck_{i:02d}a.mp4', aus / f'stueck_{i:02d}b.mp4'
                    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *ein, '-filter_complex', filt,
                                    '-t', f'{a:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                                    str(st_a)], check=True)
                    eb, mk = aus / f'ebene_{i:02d}b.png', aus / f'mini_{i:02d}.png'
                    bild_fuer({}, s['titel'], i, len(s['teile']), durchsichtig=True,
                             akzent=akzent_farbe(s)).save(eb)
                    mini_karte(karte, t['platz']).save(mk)
                    rest = dauer - a
                    ereignisse += [(t0, 'pop'), (t0 + a, 'whoosh')]
                    # Beides da und genug Zeit: erst die Aufnahme, dann das Beispiel -
                    # ein Schnitt mehr (Vorbild: Wechsel alle ~4 s).
                    if demo and aufn and rest >= 5:
                        st_c = aus / f'stueck_{i:02d}c.mp4'
                        demo_stueck(aufn, eb, mk, rest / 2, st_b)
                        demo_stueck(demo, eb, mk, rest - rest / 2, st_c)
                        liste += [f"file '{st_a.name}'", f"file '{st_b.name}'", f"file '{st_c.name}'"]
                        ereignisse.append((t0 + a + rest / 2, 'whoosh'))
                    else:
                        demo_stueck(aufn or demo, eb, mk, rest, st_b)
                        liste += [f"file '{st_a.name}'", f"file '{st_b.name}'"]
                    merken()
                    continue
                clip_b, q_b = clip_fuer(t.get('suche') or s.get('suche'), schon, dauer - a, t['text'])
                if clip_b:
                    quellen.append(q_b)
                    st_a, st_b = aus / f'stueck_{i:02d}a.mp4', aus / f'stueck_{i:02d}b.mp4'
                    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *ein, '-filter_complex', filt,
                                    '-t', f'{a:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                                    str(st_a)], check=True)
                    eb, mk = aus / f'ebene_{i:02d}b.png', aus / f'mini_{i:02d}.png'
                    bild_fuer({}, s['titel'], i, len(s['teile']), durchsichtig=True,
                             akzent=akzent_farbe(s)).save(eb)
                    mini_karte(karte, t['platz']).save(mk)
                    fb = (f'[0:v]scale={B}:{H}:force_original_aspect_ratio=increase,crop={B}:{H},setsar=1,'
                          f'fps={FPS}[v];[v][1:v]overlay=0:0[x];[x][2:v]overlay=0:0,format=yuv420p')
                    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-stream_loop', '-1', '-i', str(clip_b),
                                    '-loop', '1', '-framerate', str(FPS), '-i', str(eb),
                                    '-loop', '1', '-framerate', str(FPS), '-i', str(mk), '-filter_complex', fb,
                                    '-t', f'{dauer - a:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast',
                                    '-crf', '18', str(st_b)], check=True)
                    liste += [f"file '{st_a.name}'", f"file '{st_b.name}'"]
                    ereignisse += [(t0, 'pop'), (t0 + a, 'whoosh')]
                    merken()
                    continue
            try:
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *ein, '-filter_complex', filt,
                                '-t', f'{dauer:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                                str(stueck)], check=True)
            except subprocess.CalledProcessError:
                if not lebend:
                    raise
                # Lebende Bilder sind Kuer (Nutzer 28.10.: "mach nichts kaputt") - dann wie bisher bauen
                print(f'Einstellung {i}: lebendes Bild gescheitert, baue mit Zoom')
                ein, filt = karten_filter(ill, ebene, kpfad, zoom=True, fokus=vollbild_fokus(ill, 'gross', dauer))
                if i == 0:
                    ein = tipp_eingabe(ein, ebene, lambda n: bild_fuer(
                        t, s['titel'], i, len(shots), durchsichtig=not karte, karte=karte, akzent=akzent_farbe(s),
                        logo=logo, titel_bis=n), s['titel'], aus)
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *ein, '-filter_complex', filt,
                                '-t', f'{dauer:.3f}', '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
                                str(stueck)], check=True)
            liste.append(f"file '{stueck.name}'")
            if i and phasenstart and (H > B or t.get('name') or t.get('beat') == 'wendung'):
                ereignisse.append((t0, 'whoosh'))
            if i and (material_art == 'karte' or (modus == 'demo' and material_art == 'foto')) and material_hash != vorher_id_merk:
                ereignisse.append((t0, 'ausloeser'))  # echter Screenshot/Quellseite erscheint
            merken()
        vorab_beenden(vorab)
        (aus / 'stuecke.txt').write_text('\n'.join(liste) + '\n', encoding='utf-8')
    bildpruefung = bildplan.pruefen(bildablauf, sum(laengen), dramaturgie.videoformat(s))
    (aus / 'bildablauf.json').write_text(json.dumps(bildablauf, indent=2), encoding='utf-8')
    if bildpruefung['befunde']:
        raise ValueError('Bildablauf gesperrt: ' + '; '.join(bildpruefung['befunde']))
    zeiten['bildpruefung'] = bildpruefung
    # Quellen je Video festhalten (Rechte-Regeln, Konzept 2c) - und fuer
    # die Beschreibung („Clips: Pixabay", Bitte von Pixabay).
    musik_key = rendercache.signatur([musik_suchen(s), musik_an(s)])
    if cache.get('musik_key') == musik_key and 'musik' in cache \
            and (not cache['musik'] or Path(cache['musik']).is_file()):
        musik, musik_q = cache['musik'], cache.get('musik_quelle')
    else:
        musik, musik_q = musik_holen(musik_suchen(s)) \
            if musik_an(s) else (None, None)
    if not musik and musik_an(s):
        musik = audioqualitaet.musikbett(aus / 'musikbett.wav', technisch=bool(kanalprofil(s).get('musik_technisch')) or s.get('kanal') == 'AI Tools Explained')
        musik_q = {'quelle': 'Musik', 'seite': 'Contentfabrik: eigene synthetische Instrumentalmusik',
                   'nennung': 'Music: original instrumental generated by Contentfabrik (no third-party samples)'}
    zustand.update(musik_key=musik_key, musik=str(Path(musik).resolve()) if musik else None, musik_quelle=musik_q)
    if musik_q:
        quellen.append(musik_q)
    (aus / 'quellen.json').write_text(json.dumps(quellen, indent=2, ensure_ascii=False), encoding='utf-8')
    ereignisse = audioqualitaet.ereignisse(ereignisse, sum(laengen))
    effekte_spur(ereignisse, sum(laengen), rate, aus / 'effekte.wav',
                 glitch=bool(FORTSCHRITT['plaetze']) and 'AI' in s.get('kanal', ''), geraeusche=geraeusche)
    zeiten['effekte'] = len(ereignisse)
    # Effekte nicht in die Sidechain: nur die Stimme senkt die Musik ab
    fx = 3 if musik else 2
    musik_pegel = max(0, min(0.15, float(s.get('musik_pegel', musik_standardpegel(s)))))
    effekt_pegel = max(0, min(1.0, float(s.get('effekt_pegel', 1.0))))
    # 02.12.2026 Nutzer (Business): "spricht leise" -> Stimme je Kanal lauter gegenueber Musik/Effekten;
    # die Gesamtlautheit bleibt bei loudnorm -14 (Plattformen regeln lautere Videos ohnehin herunter).
    stimm_pegel = stimmpegel(s)

    with messen('rendern'):
        subprocess.run([
            'ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', 'stuecke.txt',
            '-i', 'stimme.wav',
            *(['-stream_loop', '-1', '-i', str(Path(musik).resolve())] if musik else []),
            '-i', 'effekte.wav',
            # Einheitlicher Look ueber Clips verschiedener Herkunft: etwas mehr
            # Kontrast/Saettigung, leicht dunklere Raender - VOR den Untertiteln.
            '-vf', f"fps={FPS},eq=contrast=1.06:saturation=1.12,vignette=PI/5,format=yuv420p,"
                   f"ass=untertitel.ass:fontsdir='{SCHRIFTEN.as_posix()}'",
            # Musik: Grundpegel -20 dB, unter der Stimme automatisch weitere ~10 dB
            # leiser (Sidechain) - die Stimme bleibt immer klar verstaendlich.
            '-filter_complex',
            ((f'[2:a]{musik_kette(musik_pegel, sum(laengen), musikpausen)}[m];'
              f'[1:a]aresample=48000,volume={stimm_pegel},asplit=2[v][sc];'
              '[m][sc]sidechaincompress=threshold=0.015:ratio=6:attack=15:release=350[md];'
              f'[{fx}:a]aresample=48000,volume={effekt_pegel}[fx];'
              '[v][md][fx]amix=inputs=3:duration=first:normalize=0,') if musik else
             (f'[1:a]aresample=48000,volume={stimm_pegel}[v];[{fx}:a]aresample=48000,volume={effekt_pegel}[fx];'
              '[v][fx]amix=inputs=2:duration=first:normalize=0,'))
            + f'loudnorm=I={lautheit(s)}:TP=-1.5:LRA=11[a]',  # Plattformnorm -14 (Konzept 4a, Punkt 6), je Stimme
            '-map', '0:v', '-map', '[a]',
            # 48 kHz Stereo: loudnorm rechnet intern hoch, und das Ergebnis
            # (96 kHz Mono) spielten Handy-Player nicht ab - gemeldet: „keine
            # Stimme hörbar", obwohl die Tonspur laut genug war (−15 dB).
            '-ar', '48000', '-ac', '2',
            '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-c:a', 'aac', '-b:a', '160k',
            '-shortest', '-movflags', '+faststart', 'short.mp4'], cwd=aus, check=True)

    zeiten['gesamt'] = round(time.time() - beginn, 1)
    zeiten['videolaenge_s'] = round(sum(laengen), 1)
    zeiten['abschnitte_s'] = [round(x, 2) for x in laengen]  # Absprung je Abschnitt (erfolg.py)
    zeiten['woerter'] = len(woerter)
    # Nutzer 31.10.2026: Videos mit und ohne Witz-Clips nach 1-2 Wochen vergleichen (lauf.verlauf_eintragen)
    arten = [q.get('art') for q in quellen if isinstance(q, dict)]
    zeiten['clips'] = {'witz': arten.count('witz'), 'archiv': arten.count('archiv')}
    rendercache.speichern(aus, zustand)
    (aus / 'messung.json').write_text(json.dumps(zeiten, indent=2), encoding='utf-8')
    print(json.dumps(zeiten, indent=2))


if __name__ == '__main__':
    try:
        main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    except BaseException as fehler:
        # GEMESSEN 09.10.2026: 8 Baufehler im Verlauf, kein einziger Grund gespeichert (nur im
        # GitHub-Log, das nach Tagen verschwindet). lauf.py uebernimmt diese Zeile in den Verlauf.
        if not isinstance(fehler, SystemExit) or fehler.code not in (0, None):
            try:
                Path(sys.argv[2], 'baufehler.txt').write_text(
                    f'{type(fehler).__name__}: {str(fehler)[:300]}', encoding='utf-8')
            except OSError:
                pass
        from skript import AnbieterNichtVerfuegbar, AuftragZuGross
        if isinstance(fehler, (AnbieterNichtVerfuegbar, AuftragZuGross)):
            sys.exit(4 if isinstance(fehler, AnbieterNichtVerfuegbar) else 5)
        raise
