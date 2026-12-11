"""
Geriye dönük denetim: yayındaki maç haberlerini bugünkü veriyle yeniden kurulan bilgi
notuna karşı denetler (salt okuma). Bitirme projesinin "gerçek veri" ölçümü.

    cd backend && python arastirma/dogrulama_gercek.py --gun 30 --csv cikti/dogrulama.csv

⚠️ Sonuçlar (sayılar, örnek cümleler) kişisel/iş metriğidir: commit'leme, Actions'ta basma.
Sınır: turnuva kaydı ve form, haberin yazıldığı andan sonra değişmiş olabilir; kayıt
kaynaklı bulgular bu yüzden fazla sayılabilir (rapor bunları ayrı gösterir).
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from database import Database                                  # noqa: E402
from etl.news_generator import FactSheetBuilder, NewsGenerator  # noqa: E402
from etl.dogrulama import bilgi_notunu_ayristir, denetle        # noqa: E402

SORGU = """
SELECT m.id, m.scheduled_at, m.winner_id, m.team_a_id, m.team_b_id,
       m.team_a_score, m.team_b_score, m.prediction_team_a, m.prediction_team_b,
       t_a.id AS ta_id, t_a.name AS ta_name, t_a.logo_url AS ta_logo,
       t_b.id AS tb_id, t_b.name AS tb_name, t_b.logo_url AS tb_logo,
       tn.id AS tn_id, tn.name AS tn_name, tn.league_name AS tn_league, tn.event_name AS tn_event,
       tn.tier AS tn_tier, g.slug AS game_slug,
       na.title, na.summary, na.content, na.created_at
FROM news_articles na
JOIN matches m ON m.id = na.match_id
LEFT JOIN teams t_a ON t_a.id = m.team_a_id
LEFT JOIN teams t_b ON t_b.id = m.team_b_id
LEFT JOIN tournaments tn ON tn.id = m.tournament_id
LEFT JOIN games g ON g.id = m.game_id
WHERE na.variant <> 'preview' AND m.status = 'finished'
  AND na.created_at >= now() - make_interval(days => %(gun)s)
ORDER BY na.created_at DESC
"""

TAKIM_SORGU = "SELECT name FROM teams WHERE game_id = (SELECT game_id FROM matches WHERE id = %s)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--gun', type=int, default=30)
    ap.add_argument('--csv', default=None)
    ap.add_argument('--takim-listesi', action='store_true', help='notta olmayan takım denetimi (yavaş)')
    args = ap.parse_args()

    gen = NewsGenerator.__new__(NewsGenerator)   # LLM gerekmez, yalnız DB yardımcıları
    with Database.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SORGU, {'gun': args.gun})
            cols = [d[0] for d in cur.description]
            satirlar = [dict(zip(cols, r)) for r in cur.fetchall()]

    sayac, kayit_kaynakli, hatali_haber = Counter(), 0, 0
    yazici = None
    if args.csv:
        os.makedirs(os.path.dirname(args.csv) or '.', exist_ok=True)
        f = open(args.csv, 'w', newline='', encoding='utf-8')
        yazici = csv.writer(f)
        yazici.writerow(['match_id', 'alan', 'tur', 'agirlik', 'ifade', 'neden', 'baslik'])

    for r in satirlar:
        mac = gen._denormalize(r)
        tn = mac['tournament'].get('id')
        notu = FactSheetBuilder.build(
            mac, gen._fetch_stats(mac['id']), gen._fetch_player_stats(mac['id']),
            rec_a=gen._fetch_tournament_record(tn, mac['team_a'].get('id')),
            rec_b=gen._fetch_tournament_record(tn, mac['team_b'].get('id')))
        paragraflar = [p for p in (r['content'] or '').split('\n\n') if p.strip()]
        makale = {'title': r['title'], 'summary': r['summary'], 'paragraphs': paragraflar}
        bilinen = []
        if args.takim_listesi:
            with Database.get_connection() as conn, conn.cursor() as cur:
                cur.execute(TAKIM_SORGU, (mac['id'],))
                bilinen = [x[0] for x in cur.fetchall() if x[0] and len(x[0]) >= 4]
        bulgular = denetle(makale, bilgi_notunu_ayristir(notu), bilinen)
        if any(b.agirlik == 'kesin' for b in bulgular):
            hatali_haber += 1
        for b in bulgular:
            sayac[(b.tur, b.agirlik)] += 1
            kayit_kaynakli += 'kayıt' in b.neden
            if yazici:
                yazici.writerow([mac['id'], b.alan, b.tur, b.agirlik, b.ifade, b.neden, r['title']])

    print(f'Denetlenen haber: {len(satirlar)} · en az bir kesin bulgulu: {hatali_haber}')
    for (tur, ag), n in sorted(sayac.items(), key=lambda x: -x[1]):
        print(f'  {tur:15s} {ag:8s} {n}')
    print(f'  (kayıt kaynaklı, sonradan değişmiş olabilir: {kayit_kaynakli})')


if __name__ == '__main__':
    main()
