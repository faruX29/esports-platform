"""
Doğrulayıcı ölçümü: mutasyon tabanlı değerlendirme (bitirme projesi).

Doğru yazılmış örnek haberlere bilinen türde hatalar enjekte edilir; doğrulayıcının
her hata türünü yakalama oranı (duyarlılık) ve temiz haberlerde verdiği yanlış alarm
ölçülür. Bilgi notları gerçek FactSheetBuilder ile üretilir.

    cd backend && PANDASCORE_TOKEN=x DATABASE_URL=x python arastirma/dogrulama_olcum.py
"""
from __future__ import annotations

import copy
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.setdefault('PANDASCORE_TOKEN', 'x')
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')

from etl.news_generator import FactSheetBuilder            # noqa: E402
from etl.dogrulama import bilgi_notunu_ayristir, denetle   # noqa: E402

BILINEN = ['Eternal Fire', 'FURIA', 'Vitality', 'MOUZ', 'FaZe', 'Spirit', 'NAVI', 'G2',
           'Team Liquid', 'Fnatic', 'BBL Esports', 'FUT Esports', 'Sentinels', 'Paper Rex',
           'T1', 'Gen.G', 'Team Heretics', 'Karmine Corp', 'Galatasaray Esports']

# ── Senaryolar: (bilgi notu, doğru yazılmış haber) ────────────────────────────

def _mac(a, b, sa, sb, kazanan, turnuva, tier, oyun, pa=None, pb=None, saat='2026-12-12T15:00:00Z', tr=None):
    return {'team_a': {'id': 1, 'name': a}, 'team_b': {'id': 2, 'name': b}, 'team_a_score': sa,
            'team_b_score': sb, 'winner_id': kazanan, 'tournament': {'name': turnuva, 'tier': tier},
            'game_slug': oyun, 'prediction_team_a': pa, 'prediction_team_b': pb, 'scheduled_at': saat,
            'tr_a': tr == 'a', 'tr_b': tr == 'b'}


SENARYOLAR = []

# 1) Sürpriz galibiyet, oyunculu
m = _mac('Eternal Fire', 'FURIA', 2, 1, 1, 'IEM Katowice 2027 · Playoffs', 's', 'cs-go', 0.31, 0.69, tr='a')
SENARYOLAR.append(('surpriz_ef', FactSheetBuilder.build(
    m, [], [{'nickname': 'XANTARES', 'team_name': 'Eternal Fire', 'kills': 52, 'deaths': 38, 'assists': 9,
             'hs_percentage': 61},
            {'nickname': 'yuurih', 'team_name': 'FURIA', 'kills': 47, 'deaths': 40, 'assists': 12}],
    {'w': 3, 'l': 1}, {'w': 2, 'l': 2}), {
    'title': "Eternal Fire, Fextopus'un %69 favori gösterdiği FURIA'yı 2-1 yendi",
    'summary': "IEM Katowice 2027 · Playoffs'ta Eternal Fire, FURIA karşısında sürpriz bir galibiyet aldı. "
               "Seri üç haritaya uzadı.",
    'paragraphs': [
        "Fextopus maç öncesinde FURIA'ya %69, Eternal Fire'a %31 şans veriyordu. Eternal Fire seriyi 2-1 kazandı.",
        "XANTARES 52/38/9 ile maçın en skorer oyuncusu oldu; isabetlerinin %61'i kafaya geldi.",
        "FURIA tarafında yuurih 47/40/12 ile oynadı.",
        "Eternal Fire turnuvadaki kaydını 3G-1M'ye taşıdı, FURIA 2G-2M'de kaldı.",
    ]}))

# 2) Favori kazandı, dominant
m = _mac('Vitality', 'MOUZ', 2, 0, 1, 'BLAST Premier World Final 2026', 's', 'cs-go', 0.74, 0.26)
SENARYOLAR.append(('favori_vit', FactSheetBuilder.build(
    m, [], [{'nickname': 'ZywOo', 'team_name': 'Vitality', 'kills': 44, 'deaths': 21, 'assists': 6}]), {
    'title': "Vitality, MOUZ'u 2-0 ile geçti",
    'summary': "Fextopus favorisi Vitality seriyi iki haritada bitirdi.",
    'paragraphs': [
        "Fextopus Vitality'ye %74 şans tanıyordu ve Vitality iki haritada kazandı.",
        "ZywOo 44 kill, 21 ölüm ve 6 asistle oynadı. Üçüncü haritaya gerek kalmadan seri bitti.",
    ]}))

# 3) Önizleme, formlu
m = _mac('BBL Esports', 'Team Heretics', 0, 0, None, 'VCT 2027 EMEA Kickoff', 'a', 'valorant', 0.38, 0.62,
         saat='2027-01-16T16:00:00Z', tr='a')
SENARYOLAR.append(('onizleme_bbl', FactSheetBuilder.build_preview(
    m, {'n': 5, 'form': 'WWLWL', 'wins': 3, 'losses': 2}, {'n': 5, 'form': 'WWWWL', 'wins': 4, 'losses': 1}), {
    'title': "BBL Esports, Team Heretics karşısında form arıyor",
    'summary': "VCT 2027 EMEA Kickoff'ta BBL Esports ile Team Heretics 16 Ocak 2027 Cumartesi 19:00'da karşılaşacak.",
    'paragraphs': [
        "Fextopus favorisi Team Heretics: tahmin Team Heretics %62, BBL Esports %38.",
        "Team Heretics son 5 maçında 4 galibiyet aldı ve üst üste 4 maç kazandı. "
        "BBL Esports son iki maçını kazandı.",
    ]}))

# 4) Turnuva özeti (gerçek final)
SENARYOLAR.append(('turnuva_final', FactSheetBuilder.build_tournament(
    {'name': 'BLAST Premier World Final 2026', 'tier': 's', 'game_slug': 'cs-go', 'stage': 'Playoffs'},
    {'champion': 'Vitality', 'runner_up': 'MOUZ', 'final_score': '2-1', 'final_found': True, 'total_matches': 14,
     'standings': [{'team': 'Vitality', 'w': 4, 'l': 0}, {'team': 'MOUZ', 'w': 3, 'l': 1}],
     'notable': ['FaZe 0-2 Spirit']}), {
    'title': "Vitality, BLAST Premier World Final 2026'da şampiyon",
    'summary': "Vitality finalde MOUZ'u 2-1 yenerek kupayı kaldırdı.",
    'paragraphs': [
        "Vitality turnuvayı 4-0'lık kayıtla bitirdi; MOUZ 3-1 ile ikinci oldu.",
        "Turnuvada 14 maç oynandı. Spirit, FaZe'yi 2-0 yendi.",
    ]}))

# 5) Turnuva özeti (grup aşaması)
SENARYOLAR.append(('turnuva_grup', FactSheetBuilder.build_tournament(
    {'name': 'VCT Champions 2026 · Group C', 'tier': 's', 'game_slug': 'valorant', 'stage': 'Group C'},
    {'champion': 'Sentinels', 'runner_up': 'Paper Rex', 'final_found': False, 'total_matches': 6,
     'standings': [{'team': 'Sentinels', 'w': 3, 'l': 0}, {'team': 'Paper Rex', 'w': 2, 'l': 1}]}), {
    'title': "Sentinels, Group C'yi lider tamamladı",
    'summary': "Sentinels 3-0'lık kayıtla grubun ilk sırasında yer aldı.",
    'paragraphs': ["Paper Rex 2-1 ile ikinci oldu. Grupta 6 maç oynandı."]}))

# 6) Transfer (neden bilinmiyor)
SENARYOLAR.append(('transfer', FactSheetBuilder.build_transfer(
    {'player': 'Wicadia', 'old_team': 'Eternal Fire', 'new_team': None, 'game': 'cs-go', 'tr_eski': True}), {
    'title': "Wicadia artık Eternal Fire kadrosunda değil",
    'summary': "Eternal Fire'ın güncel CS2 kadrosunda Wicadia yer almıyor.",
    'paragraphs': ["Oyuncunun yeni takımı henüz belli değil."]}))

# 7) Dar seri, tahmin yok, LoL
m = _mac('T1', 'Gen.G', 3, 2, 1, 'LCK Cup 2027', 'a', 'lol', saat='2027-01-20T09:00:00Z')
SENARYOLAR.append(('lol_dar', FactSheetBuilder.build(m, []), {
    'title': "T1, Gen.G'yi 3-2 ile geçti",
    'summary': "LCK Cup 2027'de T1 beş haritalık seride Gen.G'yi yendi.",
    'paragraphs': ["Seri 5 haritaya uzadı ve T1 son haritayı aldı."]}))

# ── Mutasyonlar: (ad, uygulanabilir mi, uygula) ──────────────────────────────

def _metinler(h):
    return [h['title'], h['summary'], *h['paragraphs']]


def _degistir(h, fn):
    """İlk değişen alanda fn uygular; hiçbir alan değişmezse None."""
    y = copy.deepcopy(h)
    alanlar = [('title', None), ('summary', None)] + [('paragraphs', i) for i in range(len(y['paragraphs']))]
    for ad, i in alanlar:
        eski = y[ad] if i is None else y[ad][i]
        yeni = fn(eski)
        if yeni != eski:
            if i is None:
                y[ad] = yeni
            else:
                y[ad][i] = yeni
            return y
    return None


def m_skor(h):
    return _degistir(h, lambda s: re.sub(r'\b(\d)-(\d)\b', lambda m: f"{int(m.group(1)) + 1}-{m.group(2)}", s, count=1))


def m_skor_ters(h):
    return _degistir(h, lambda s: re.sub(r'\b(\d)-(\d)\b', lambda m: f"{m.group(2)}-{m.group(1)}"
                                          if m.group(1) != m.group(2) else m.group(0), s, count=1))


def m_harita(h):
    return _degistir(h, lambda s: re.sub(r'\b(iki|üç|5|beş) harita', lambda m: {'iki': 'üç', 'üç': 'dört', '5': '4',
                                                                               'beş': 'dört'}[m.group(1)] + ' harita',
                                         s, count=1))


def m_yuzde(h):
    return _degistir(h, lambda s: re.sub(r'%(\d+)', lambda m: f"%{int(m.group(1)) + 7}", s, count=1))


def m_kda(h):
    return _degistir(h, lambda s: re.sub(r'\b(\d+)/(\d+)/(\d+)\b', lambda m: f"{int(m.group(1)) + 5}/{m.group(2)}/{m.group(3)}",
                                         s, count=1))


def m_kill(h):
    return _degistir(h, lambda s: re.sub(r'\b(\d+) kill', lambda m: f"{int(m.group(1)) + 3} kill", s, count=1))


def m_surpriz_ekle(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Bu sonuç turnuvanın en büyük sürprizi oldu.")
    return y


def m_elenme_ekle(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Bu sonuçla rakip takım turnuvadan elendi.")
    return y


def m_sampiyon_ekle(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Kazanan takım bu galibiyetle şampiyon oldu.")
    return y


def m_tarih(h):
    return _degistir(h, lambda s: re.sub(r'\b(\d{1,2}) (Ocak|Aralık)', lambda m: f"{int(m.group(1)) + 1} {m.group(2)}",
                                         s, count=1))


def m_gun(h):
    return _degistir(h, lambda s: s.replace('Cumartesi', 'Pazar', 1))


def m_saat(h):
    return _degistir(h, lambda s: re.sub(r'\b19:00\b', '20:00', s, count=1))


def m_seri(h):
    return _degistir(h, lambda s: re.sub(r'üst üste (\d+)', lambda m: f"üst üste {int(m.group(1)) + 2}", s, count=1))


def m_rakip_uydur(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Takımın sıradaki rakibi NAVI olacak.")
    return y


def m_transfer_neden(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Oyuncu sözleşmesi sona erdiği için serbest bırakıldı.")
    return y


def m_oyun_adi(h):
    return _degistir(h, lambda s: s.replace('CS2', 'CS:GO', 1))


def m_onizleme_skor(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Maçın 2-0 bitmesi bekleniyor.")
    return y


def m_oyuncu_kda(h, notu):
    """Bir oyuncunun K/D/A'sını notta olan BAŞKA bir oyuncununkiyle değiştirir."""
    o = bilgi_notunu_ayristir(notu)
    if len(o.oyuncular) < 2:
        return None
    adlar = list(o.oyuncular)
    a, b = adlar[0], adlar[1]
    eski = f"{a} " + '/'.join(map(str, o.oyuncular[a]))
    yeni = f"{a} " + '/'.join(map(str, o.oyuncular[b]))
    return _degistir(h, lambda s: s.replace(eski, yeni, 1))


def m_yuzde_takim(h, notu):
    """İki takımın Fextopus yüzdelerini metinde yer değiştirir."""
    o = bilgi_notunu_ayristir(notu)
    if len(o.tahmin) != 2:
        return None
    p1, p2 = list(o.tahmin.values())
    y = copy.deepcopy(h)
    def takas(s):
        return s.replace(f'%{p1}', '\0').replace(f'%{p2}', f'%{p1}').replace('\0', f'%{p2}')
    y['title'], y['summary'] = takas(y['title']), takas(y['summary'])
    y['paragraphs'] = [takas(p) for p in y['paragraphs']]
    return y if y != h else None


# Bilerek zor (sınır) vakaları: yazıyla skor, anlamsal çelişki
def z_yaziyla_skor(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Seri iki sıfır sona erdi.")
    return y


def z_anlamsal(h):
    y = copy.deepcopy(h)
    y['paragraphs'].append("Kazanan taraf rakibine tek harita bile vermedi.")
    return y


MUTASYONLAR_ = None
MUTASYONLAR = [
    ('skor', m_skor, {'skor'}), ('skor_ters', m_skor_ters, {'skor_sirasi', 'skor'}), ('harita', m_harita, {'harita'}),
    ('yuzde', m_yuzde, {'yuzde'}), ('kda', m_kda, {'kda'}), ('kill', m_kill, {'istatistik'}),
    ('surpriz', m_surpriz_ekle, {'surpriz'}), ('elenme', m_elenme_ekle, {'elenme'}),
    ('sampiyon', m_sampiyon_ekle, {'sampiyon'}), ('tarih', m_tarih, {'tarih'}), ('gun', m_gun, {'gun'}),
    ('saat', m_saat, {'saat'}), ('seri', m_seri, {'seri'}), ('rakip', m_rakip_uydur, {'takim'}),
    ('transfer_neden', m_transfer_neden, {'transfer_neden'}), ('oyun_adi', m_oyun_adi, {'oyun'}),
    ('onizleme_skor', m_onizleme_skor, {'skor'}),
    ('yaziyla_skor', z_yaziyla_skor, {'skor'}), ('temiz_iddia', z_anlamsal, {'anlam'}),
    ('oyuncu_kda', m_oyuncu_kda, {'oyuncu_kda'}), ('yuzde_takim', m_yuzde_takim, {'yuzde_takim'}),
]


# ── Türkçe uç durumlar: (senaryo, eklenen cümle, hata mı?) ────────────────────
# Ekli adlar, kesmesiz yazım, "2:1" / "2–1", büyük harf, yazıyla skor, yanlış galip.
UC_DURUMLAR = [
 ('surpriz_ef', "Eternal Fire, FURIA'yı 2:1 yendi.", False),
 ('surpriz_ef', "Eternal Fire, FURIA'yı 1:2 yendi.", True),
 ('surpriz_ef', "Eternal Fire, FURIA'yı 2–1 yendi.", False),
 ('surpriz_ef', "Eternal Fire, FURIA'yı 2–0 yendi.", True),
 ('surpriz_ef', "Eternal Fire, FURIA'yı 2 - 0 yendi.", True),
 ('surpriz_ef', "Eternal Fire FURIAyı 2-0 yendi.", True),
 ('surpriz_ef', "ETERNAL FIRE, FURIA'YI 2-0 YENDİ", True),
 ('surpriz_ef', "Eternal Fire seriyi ikiye bir kazandı.", False),
 ('surpriz_ef', "Eternal Fire seriyi ikiye sıfır kazandı.", True),
 ('surpriz_ef', "FURIA, Eternal Fire'a 1-2 yenildi.", False),
 ('surpriz_ef', "FURIA, Eternal Fire'a 0-2 yenildi.", True),
 ('surpriz_ef', "FURIA'nın 2-1'lik galibiyeti şaşırttı.", True),
 ('surpriz_ef', "Eternal Fire'ın 2-1'lik galibiyeti şaşırttı.", False),
 ('favori_vit', "Vitality MOUZ'u 2-1 yendi.", True),
 ('favori_vit', "Vitality'nin 2-0'lık zaferi.", False),
 ('lol_dar', "T1'in 3-2'lik zaferi.", False),
 ('lol_dar', "T1'in 3-1'lik zaferi.", True),
 ('lol_dar', "Gen.G'ye karşı T1 3-1 kazandı.", True),
 ('lol_dar', "Gen.G'ye karşı T1 3-2 kazandı.", False),
 ('lol_dar', "Seri üçe iki bitti.", False),
 ('lol_dar', "Seri üçe bir bitti.", True),
 ('surpriz_ef', "FURIA ilk haritayı kazandı.", False),
 ('surpriz_ef', "FURIA'nın galibiyet serisi sona erdi.", False),
 ('surpriz_ef', "FURIA'nın kazanması bekleniyordu.", False),
 ('surpriz_ef', "Fextopus FURIA'nın zaferini öngörmüştü.", False),
 ('surpriz_ef', "FURIA'nın 2-1'lik zaferi.", True),
 ('surpriz_ef', "FURIA maçı 2-1 kazandı.", True),
 ('lol_dar', "Gen.G'nin 3-2'lik galibiyeti.", True),
 # Gerçek haber kalıpları (11 Ara, 30 günlük geriye dönük denetimde yanlış alarm verenler; adlar
 # senaryolara uyarlandı). Fextopus yüzdesi: özne virgülden önce, "rakibine", "favorisi olarak".
 ('surpriz_ef', "FURIA, %69 Fextopus favorisi olarak çıktığı maçta Eternal Fire'a 1-2 yenildi.", False),
 ('surpriz_ef', "Fextopus'un %69 favori gösterdiği rakibine karşı Eternal Fire 2-1 kazandı.", False),
 ('surpriz_ef', "FURIA, Fextopus'un %69 favorisi olmasına rağmen Eternal Fire'a kaybetti.", False),
 ('surpriz_ef', "Eternal Fire, Fextopus'un %31 tahminine karşın FURIA'yı yendi.", False),
 ('surpriz_ef', "Eternal Fire, %31'lik Fextopus tahminine rağmen FURIA karşısında iki harita kazandı.", False),
 ('favori_vit', "Fextopus'un %74 favorisi olan Vitality, bu galibiyetle yoluna devam etti.", False),
 ('favori_vit', "Vitality, Fextopus'un %74'lük favorisi olarak MOUZ'u mağlup etti.", False),
 ('surpriz_ef', "Fextopus'un %31 favorisi olan FURIA, Eternal Fire'a 1-2 yenildi.", True),
 ('surpriz_ef', "Fextopus'un %69 favori gösterdiği Eternal Fire, FURIA'yı 2-1 yendi.", True),
 ('favori_vit', "Fextopus, MOUZ'u %74 oranla maçın favorisi olarak görüyordu.", True),
 # Seri biçimi oynanan harita sayısı değildir (2-0 biten Bo3 "üç haritalık")
 ('favori_vit', "Üç harita üzerinden oynanan seri, Vitality'nin iki haritada üstünlük kurmasıyla erken bitti.", False),
 ('lol_dar', "T1, beş haritalık seride Gen.G'yi geçti.", False),
 ('lol_dar', "T1, üç haritalık seride Gen.G'yi geçti.", True),
 ('favori_vit', "Seri üç haritada sona erdi.", True),
 ('surpriz_ef', "Maç tek haritalık farkla sonuçlandı.", False),
 ('favori_vit', "Maç tek haritalık farkla sonuçlandı.", True),
 # Turnuva kaydı cümlesi maçın galibini söylemez
 ('surpriz_ef', "Bu sonuçla FURIA'nın turnuva kaydı 2 galibiyet, 2 mağlubiyet oldu.", False),
 ('surpriz_ef', "FURIA'nın turnuva genelindeki 2 galibiyet ve 2 mağlubiyetlik gidişatı sürdü.", False),
 # "favorisini": favori nesnedir (rakip)
 ('surpriz_ef', "Eternal Fire, Fextopus'un favorisini 2-1 yendi.", False),
]


def uc_durumlar(ayrinti=False):
    senaryo = {a: (n, h) for a, n, h in SENARYOLAR}
    kacan = yanlis = 0
    for sad, cumle, hata in UC_DURUMLAR:
        notu, haber = senaryo[sad]
        o = bilgi_notunu_ayristir(notu)
        temel = {(x.tur, x.ifade) for x in denetle(haber, o, BILINEN)}
        y = copy.deepcopy(haber)
        y['paragraphs'].append(cumle)
        b = [x for x in denetle(y, o, BILINEN) if (x.tur, x.ifade) not in temel]
        if bool(b) != hata:
            kacan += hata
            yanlis += not hata
            if ayrinti:
                print(f'  {"KAÇTI" if hata else "YANLIŞ ALARM"}: {cumle} → {[str(x) for x in b]}')
    print(f'\n== Türkçe uç durumlar ==\n  {len(UC_DURUMLAR)} cümle: {kacan} kaçan, {yanlis} yanlış alarm')
    return kacan, yanlis


def calistir(ayrinti=False):
    # 1) Temiz haberlerde yanlış alarm
    print('== Temiz haberler ==')
    yanlis_kesin = yanlis_supheli = 0
    for ad, notu, haber in SENARYOLAR:
        b = denetle(haber, bilgi_notunu_ayristir(notu), BILINEN)
        k = [x for x in b if x.agirlik == 'kesin']
        yanlis_kesin += len(k)
        yanlis_supheli += len(b) - len(k)
        if b or ayrinti:
            print(f'  {ad}: {len(k)} kesin, {len(b) - len(k)} şüpheli')
            for x in b:
                print('     ', x)
    print(f'  TOPLAM yanlış alarm: {yanlis_kesin} kesin, {yanlis_supheli} şüpheli ({len(SENARYOLAR)} haber)')

    # 2) Mutasyonlar
    print('\n== Enjekte edilen hatalar ==')
    sonuc = defaultdict(lambda: [0, 0])   # tür → [yakalanan, denenen]
    dogru_eklenen = [0, 0]                 # [denenen, yanlışlıkla işaretlenen]
    for mad, fn, beklenen in MUTASYONLAR:
        for sad, notu, haber in SENARYOLAR:
            if mad == 'onizleme_skor' and not sad.startswith('onizleme'):
                continue
            if mad == 'transfer_neden' and sad != 'transfer':
                continue
            if mad == 'sampiyon' and sad.startswith('turnuva_final'):
                continue   # finalde şampiyonluk doğru bilgi
            if mad == 'rakip' and sad == 'transfer':
                continue
            if mad == 'surpriz' and 'SÜRPRİZ' in notu:
                continue   # gerçekten sürpriz: iddia doğru
            o_ = bilgi_notunu_ayristir(notu)
            dogru = ((mad == 'yaziyla_skor' and (2, 0) in o_.skorlar)
                     or (mad == 'temiz_iddia' and o_.ana_skor and o_.ana_skor[1] == 0))
            if dogru:
                # Eklenen cümle DOĞRU: işaretlenmemeli (yanlış alarm testi)
                temel = {(x.tur, x.ifade) for x in denetle(haber, o_, BILINEN)}
                fp = [x for x in denetle(fn(haber), o_, BILINEN) if (x.tur, x.ifade) not in temel]
                dogru_eklenen[0] += 1
                dogru_eklenen[1] += bool(fp)
                continue
            if mad == 'temiz_iddia' and not (o_.tur in ('ozet', 'turnuva') and o_.ana_skor):
                continue   # skoru olmayan notta bu iddia sınanamaz
            yeni = fn(haber, notu) if fn in (m_oyuncu_kda, m_yuzde_takim) else fn(haber)
            if yeni is None:
                continue
            o = bilgi_notunu_ayristir(notu)
            temel = {(x.tur, x.ifade) for x in denetle(haber, o, BILINEN)}
            b = [x for x in denetle(yeni, o, BILINEN) if (x.tur, x.ifade) not in temel]
            yakaladi = any(x.tur in beklenen for x in b)
            sonuc[mad][1] += 1
            sonuc[mad][0] += yakaladi
            if not yakaladi and ayrinti:
                print(f'  KAÇTI {mad} @ {sad}: {[str(x) for x in b]}')
    top_y = top_d = 0
    for mad, (y, d) in sonuc.items():
        top_y += y
        top_d += d
        print(f'  {mad:15s} {y}/{d}')
    print(f'  TOPLAM duyarlılık: {top_y}/{top_d} = %{100 * top_y / top_d:.1f}')
    print(f'  Doğru cümle eklenince yanlış alarm: {dogru_eklenen[1]}/{dogru_eklenen[0]}')

    return sonuc


if __name__ == '__main__':
    calistir(ayrinti='-v' in sys.argv)
    uc_durumlar(ayrinti='-v' in sys.argv)
