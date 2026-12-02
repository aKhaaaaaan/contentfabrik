"""Hoerprobe Dramatik Business (Nutzer 02.12.2026 nach Probe George +20 %: "Geschwindigkeit ist gut, aber Emotionen
fehlen noch, Dramatik fehlt"). Kokoro George kann keine Gefuehle spielen -> Gemini-Stimmen mit Regie je Abschnitt
gegen George, dasselbe echte Skript (Uniqlo), alle auf -11 LUFS. Nichts wird umgestellt; Antwort in Telegram.
Kosten (ai.google.dev/gemini-api/docs/pricing, 02.12.): 0,00225 $ je 10 s -> Probe ca. 3 Cent.

Aufruf: python fabrik/dramatikprobe.py proben/
"""
import io
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import bauen  # noqa: E402
import dramaturgie  # noqa: E402
import stimme_gemini  # noqa: E402

SKRIPT = 'vorrat/business-origin-stories/uniqlo-d666594cce15.json'
# Aeltere/tiefe Erzaehler (Google-Stimmliste: Gacrux "mature", Algenib "gravelly", Charon "informative") + Fenrir
# (Business 29.10. gewaehlt, "excitable").
STIMMEN = ['Gacrux', 'Algenib', 'Charon', 'Fenrir']
WAHL = {
    'stil': ('legendary movie-trailer narrator telling a true business story, deep and gripping, dramatic and '
             'emotional, strong contrasts between loud and quiet, suspense in every pause, never flat or monotone, '
             'fast punchy short-video pacing'),
    'regie': {
        'hook': 'explosive disbelief on the very first word, loud and urgent, then a sharp stop',
        'erklaerung': 'intense storyteller painting the scene, energy rising',
        'beleg': 'grave and heavy, hit every number and year like a drum, the failure hurts',
        'frage': 'suddenly quiet and tense, leaning into the mic, slow and ominous',
        'wendung': 'whisper the first words, hold a dramatic pause, then the last line explodes with triumph',
        'aufloesung': 'big, proud, epic payoff you can feel, warm and powerful'},
    'laute': {'frage': '<short pause>', 'wendung': '<long pause> <whispers>', 'aufloesung': '<gasp>'},
}


def lautheit(roh_wav, ziel=-11):
    """Wie das fertige Business-Video (bauen.lautheit)."""
    aus = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', 'pipe:0', '-af', f'loudnorm=I={ziel}:TP=-1.5:LRA=11',
                          '-ar', '48000', '-ac', '1', '-f', 'wav', 'pipe:1'], input=roh_wav, capture_output=True,
                         check=True).stdout
    return aus


def wav_bytes(ton, rate):
    b = io.BytesIO()
    with wave.open(b, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(ton, -1, 1) * 32767).astype(np.int16).tobytes())
    return b.getvalue()


def gemini(teile, stimme):
    stuecke, rate = [], 24000
    for text, stil in bauen.regie_bloecke(teile, WAHL):
        with wave.open(io.BytesIO(stimme_gemini.sprechen(text, stimme, stil)[0])) as w:
            rate = w.getframerate()
            stuecke.append(np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768)
    return np.concatenate(bauen.regie_naht(stuecke, rate)), rate


def main(aus):
    aus = Path(aus)
    aus.mkdir(parents=True, exist_ok=True)
    s = json.loads(Path(SKRIPT).read_text(encoding='utf-8'))['skript']
    liste = []
    ton, rate, _, _ = bauen.kokoro_ton(s, s.get('tempo', 1.05), dramaturgie.laengen(s))
    proben = [('George (heute, +20 %)', lambda: (ton, rate))] + [
        (f'Gemini {st} mit Regie', lambda st=st: gemini(s['teile'], st)) for st in STIMMEN]
    for nr, (name, machen) in enumerate(proben, 1):
        try:
            t, r = machen()
        except (RuntimeError, KeyError) as e:
            print(f'Probe {nr} ({name}) nicht erzeugt: {str(e)[:300]}')
            continue
        datei = f'{nr}_{name.split()[0].lower()}_{name.split()[1].lower()}.wav'
        (aus / datei).write_bytes(lautheit(wav_bytes(t, r)))
        liste.append({'nr': nr, 'datei': datei, 'name': name})
        print(f'Probe {nr}: {name}, {len(t) / r:.1f} s')
    hinweis = ('🎭 Dramatik-Probe Business: dasselbe Uniqlo-Skript, alle gleich laut (-11 LUFS). 1 = George wie ab '
               'jetzt (+20 %), 2-5 = Gemini-Stimmen, die Gefuehle spielen (Regie je Abschnitt: Schock, Fluestern, '
               'Pause, Triumph). Gemini-Tempo ist hier natuerlich; im Video passe ich es an. '
               'Antworte hier: Stimme: N')
    (aus / 'proben.json').write_text(json.dumps({'herkunft': 'Dramatikprobe', 'hinweis': hinweis, 'proben': liste},
                                                ensure_ascii=False, indent=1), encoding='utf-8')
    return 0 if len(liste) > 1 else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
