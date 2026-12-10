# -*- coding: utf-8 -*-
"""feXt — maç ve haber paylaşım kartları (og:image, 1200x630 JPEG).

Cloudflare Functions'ta istek başına 10 ms CPU var; eski `@vercel/og` kartı ~1,7 sn
harcıyordu. Kartlar burada önceden çizilir, Supabase Storage `paylasim` kovasına
konur, adresi `matches.kart_url` / `news_articles.kart_url`'ye yazılır; bot HTML'i
(frontend/lib/botHtml.js) onu og:image yapar, yoksa og-default.jpg.

Kullanım:
  python kart.py                       # adayları tara, değişeni çiz + yükle + DB'ye yaz
  python kart.py --kuru                # yalnız çiz, social/cikti/kart/ altına kaydet
  python kart.py --kuru --mac 123 --haber <uuid>   # tek kayıt dene (pencere dışı da olur)

Adaylar: son 7 gün + önümüzdeki 14 gündeki dizine açık maçlar (site haritası ve
bot HTML'indeki `macDizinDisi` ile aynı kural: S/A/B ya da Türk takımlı, iptal
değil) ve son 7 günün haberleri. Dosya adı kartın içeriğinin özetini taşır
(`mac/<id>-<özet>.jpg`): skor, durum, tahmin ya da başlık değişince özet değişir,
kart yeniden çizilir, eskisi silinir. Tasarım değişince KART_SURUM'u artır.

Yükleme: servis anahtarı GitHub'da yok → Edge Function `paylasim-karti`
(supabase/functions/paylasim-karti), kimlik `x-cron-secret` (Vault
`push_cron_secret`, gorsel-yedek ile ortak; DATABASE_URL ile okunur).

Repo PUBLIC: loga sayı/boyut/hata gövdesi basılmaz (CLAUDE.md).
"""
import argparse, hashlib, io, json, os, re, sys, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta, timezone
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import psycopg

BASE = os.path.dirname(os.path.abspath(__file__))
YOL = lambda *p: os.path.join(BASE, *p)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE, '..', 'backend', '.env'))
except Exception:
    pass

KART_SURUM = 1
KOVA = 'paylasim'
# Herkese açık proje adresi (frontend paketinde de var); ortamdan ezilebilir.
SUPABASE_URL = (os.environ.get('SUPABASE_URL') or 'https://owepdnaivhrpadapbtxb.supabase.co').rstrip('/')
FONKSIYON = f'{SUPABASE_URL}/functions/v1/paylasim-karti'

W, H = 1200, 630
BG = (11, 15, 25)
INK, DIM, MUTE = (248, 250, 252), (148, 163, 184), (100, 116, 139)
PEMBE, MOR, MOR_K = (221, 72, 136), (194, 92, 208), (106, 41, 127)
CANLI, YESIL = (255, 70, 85), (70, 182, 88)
FD = YOL('fonts') + os.sep
_fc = {}
def F(ad, boy):
    k = (ad, boy)
    if k not in _fc:
        _fc[k] = ImageFont.truetype(FD + f'Inter-{ad}.ttf', boy)
    return _fc[k]

AY = ['Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran', 'Temmuz', 'Ağustos',
      'Eylül', 'Ekim', 'Kasım', 'Aralık']
# DB'deki slug'lar: valorant, csgo, lol. Renkler theme.js GAME_COLORS.
OYUN = {'valorant': ('VALORANT', (232, 88, 106), 'valorant'),
        'csgo': ('COUNTER-STRIKE 2', (224, 162, 77), 'cs2'),
        'cs2': ('COUNTER-STRIKE 2', (224, 162, 77), 'cs2'),
        'lol': ('LEAGUE OF LEGENDS', (198, 162, 74), 'lol'),
        'dota2': ('DOTA 2', (178, 74, 85), 'dota2')}
HABER_ETIKETI = {'preview': 'MAÇ ÖNİZLEMESİ', 'transfer': 'TRANSFER', 'tournament': 'TURNUVA ÖZETİ',
                 'haftalik': 'HAFTALIK ÖZET'}
YER_TUTUCU_TARAF = {'Serbest', 'Kadro dışı'}   # transferde takım değil (NewsCover.jsx ile aynı)
LOGO_HOST_RE = re.compile(r'^https://([a-z0-9-]+\.)*(pandascore\.co|supabase\.co)/', re.I)
# Inter'de olmayan simgeler (hero_score "🏆 FUT Esports" gibi) kutu olarak çıkmasın
EMOJI_RE = re.compile('[\U0001F000-\U0001FFFF☀-➿️‍⭐⬆↔-⇿]')

def temiz(s):
    return re.sub(r'\s+', ' ', EMOJI_RE.sub('', str(s or ''))).strip()

def tr_tarih(dt):
    t = dt.astimezone(timezone(timedelta(hours=3)))
    return f'{t.day} {AY[t.month - 1]} {t.year}', t.strftime('%H:%M')

def etkinlik_adi(lig, etkinlik, sahne=None, gorunen=None):
    """Middleware'deki turnuvaAdi() ile aynı: lig + etkinlik (+ sahne)."""
    if gorunen:
        return gorunen
    lig, etkinlik, sahne = (str(x or '').strip() for x in (lig, etkinlik, sahne))
    tam = etkinlik
    if lig and etkinlik and not etkinlik.casefold().startswith(lig.casefold()):
        tam = f'{lig} {etkinlik}'
    elif lig and not etkinlik:
        tam = lig
    if not tam:
        return sahne
    if not sahne or sahne.casefold() in tam.casefold():
        return tam
    return f'{tam} · {sahne}'

# ── Logo ──────────────────────────────────────────────────────────────────
_logo = {}
def logo_ham(url, tid=None):
    """elle/<takim_id>.png > önbellek > indirme. Koyu renksiz çizim beyazlatılır
    (radar.py ile aynı kural: düşük doygunluk VE düşük parlaklık)."""
    k = (url, tid)
    if k in _logo:
        return _logo[k]
    im, elle = None, YOL('elle', f'{tid}.png') if tid else None
    if elle and os.path.exists(elle):
        yol = elle
    elif url and LOGO_HOST_RE.match(url):
        yol = YOL('onbellek', 'kart', hashlib.sha1(url.encode()).hexdigest()[:16] + '.img')
        if not os.path.exists(yol):
            try:
                os.makedirs(os.path.dirname(yol), exist_ok=True)
                req = urllib.request.Request(url, headers={'User-Agent': 'feXt/1.0'})
                with urllib.request.urlopen(req, timeout=20) as r:
                    veri = r.read(2 * 1024 * 1024)
                with open(yol, 'wb') as f:
                    f.write(veri)
            except Exception:
                yol = None
    else:
        yol = None
    if yol:
        try:
            im = Image.open(yol).convert('RGBA')
        except Exception:
            im = None
    if im is not None:
        bb = im.split()[-1].getbbox()
        if bb:
            im = im.crop(bb)
        if yol != elle:
            kucuk = im.copy(); kucuk.thumbnail((96, 96))
            hsv = kucuk.convert('RGB').convert('HSV')
            s, v, a = hsv.split()[1].tobytes(), hsv.split()[2].tobytes(), kucuk.split()[-1].tobytes()
            ts = tv = n = 0
            for sv, vv, al in zip(s, v, a):
                if al > 40:
                    ts += sv; tv += vv; n += 1
            if n and ts / n < 60 and tv / n < 95:
                im = Image.merge('RGBA', (Image.new('L', im.size, 236),) * 3 + (im.split()[-1],))
    _logo[k] = im
    return im

def logo_kutusu(url, ad, ac, boy, tid=None, kisi=False):
    """boy x boy RGBA: logo ya da baş harfler / kişi simgesi."""
    c = Image.new('RGBA', (boy, boy), (0, 0, 0, 0))
    im = None if kisi else logo_ham(url, tid)
    if im is not None:
        sc = min(boy / im.width, boy / im.height)
        im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), Image.LANCZOS)
        c.paste(im, ((boy - im.width) // 2, (boy - im.height) // 2), im)
        return c
    d = ImageDraw.Draw(c)
    d.rounded_rectangle([0, 0, boy - 1, boy - 1], boy // 5, fill=(28, 34, 48, 255), outline=(58, 68, 90, 255), width=2)
    if kisi:
        # Basit kişi simgesi (UserRound): baş + omuz
        r = boy * 0.16
        cx, cy = boy / 2, boy * 0.38
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=DIM, width=max(2, boy // 30))
        d.arc([boy * 0.24, boy * 0.56, boy * 0.76, boy * 1.02], 200, 340, fill=DIM, width=max(2, boy // 30))
        return c
    h = (ac if ac and len(ac) <= 4 else ''.join(w[0] for w in (ad or '?').split()[:2])).upper()[:3] or '?'
    f = F('Bold', int(boy * 0.34))
    d.text((boy / 2, boy / 2), h, font=f, fill=(170, 180, 200), anchor='mm')
    return c

# ── Ortak çizim ───────────────────────────────────────────────────────────
def zemin():
    c = Image.new('RGB', (W, H), BG)
    p = Image.new('RGB', (W, H), BG)
    pd = ImageDraw.Draw(p)
    pd.ellipse([-260, -300, 560, 420], fill=(90, 34, 80))
    pd.ellipse([700, 300, 1500, 980], fill=(60, 30, 100))
    c = Image.blend(c, p.filter(ImageFilter.GaussianBlur(160)), 0.55)
    # Üst marka şeridi (og-default.jpg ile aynı: pembe → mor)
    d = ImageDraw.Draw(c)
    for x in range(W):
        t = x / (W - 1)
        renk = tuple(int(PEMBE[i] + (MOR_K[i] - PEMBE[i]) * t) for i in range(3))
        d.line([(x, 0), (x, 5)], fill=renk)
    return c

_marka = None
def marka(yuk=40):
    global _marka
    if _marka is None:
        m = Image.open(YOL('assets', 'logo-yatay-seffaf.png')).convert('RGBA')
        bb = m.split()[-1].getbbox()
        _marka = m.crop(bb) if bb else m
    return _marka.resize((int(_marka.width * yuk / _marka.height), yuk), Image.LANCZOS)

def hap(c, xy, metin, font, renk_yazi, renk_zemin, renk_cizgi, sag=False, ikon=None):
    """Yuvarlak etiket. sag=True: xy sağ üst köşe. Genişliği döner."""
    d = ImageDraw.Draw(c, 'RGBA')
    tw = d.textlength(metin, font=font)
    ik_w = (ikon.width + 10) if ikon else 0
    w, h = int(tw + ik_w + 36), 44
    x, y = (xy[0] - w, xy[1]) if sag else xy
    d.rounded_rectangle([x, y, x + w, y + h], h // 2, fill=renk_zemin, outline=renk_cizgi, width=2)
    if ikon:
        c.paste(ikon, (x + 18, y + (h - ikon.height) // 2), ikon)
    d.text((x + 18 + ik_w, y + h / 2), metin, font=font, fill=renk_yazi, anchor='lm')
    return w

def oyun_ikonu(slug, boy=24):
    ik = OYUN.get(slug, (None, None, None))[2]
    p = YOL('assets', 'oyun', f'{ik}.png') if ik else None
    if not p or not os.path.exists(p):
        return None
    gi = Image.open(p).convert('RGBA')
    return gi.resize((int(gi.width * boy / gi.height), boy), Image.LANCZOS)

def ust_satir(c, slug, sag_metin=None, sag_renk=None):
    etiket, renk, _ = OYUN.get(slug, ('ESPOR', MOR, None))
    hap(c, (56, 40), etiket, F('Bold', 20), INK, renk + (46,), renk + (150,), ikon=oyun_ikonu(slug))
    if sag_metin:
        r = sag_renk or DIM
        hap(c, (W - 56, 40), sag_metin, F('Bold', 20), INK if sag_renk else (226, 232, 240),
            r + (40,) if sag_renk else (255, 255, 255, 16), r + (150,) if sag_renk else (255, 255, 255, 40), sag=True)

def alt_satir(c, sol_metin=None):
    d = ImageDraw.Draw(c)
    d.line([(56, 548), (W - 56, 548)], fill=(34, 42, 60), width=2)
    m = marka(44)
    c.paste(m, (W - 56 - m.width, 565), m)
    if sol_metin:
        d.text((56, 587), sol_metin, font=F('SemiBold', 24), fill=DIM, anchor='lm')

def sigdir(d, metin, font_ad, boylar, genislik):
    """Metni genişliğe sığdıran en büyük boy; sığmazsa en küçükte '…' ile kırpar."""
    for b in boylar:
        f = F(font_ad, b)
        if d.textlength(metin, font=f) <= genislik:
            return metin, f
    f = F(font_ad, boylar[-1])
    while metin and d.textlength(metin + '…', font=f) > genislik:
        metin = metin[:-1]
    return metin.rstrip() + '…', f

def sar(d, metin, font, genislik, maks_satir):
    kelimeler, satirlar, s = metin.split(), [], ''
    for k in kelimeler:
        aday = f'{s} {k}'.strip()
        if d.textlength(aday, font=font) <= genislik:
            s = aday
        else:
            if s:
                satirlar.append(s)
            s = k
    if s:
        satirlar.append(s)
    if len(satirlar) > maks_satir:
        satirlar = satirlar[:maks_satir]
        son = satirlar[-1]
        while son and d.textlength(son + '…', font=font) > genislik:
            son = son[:-1]
        satirlar[-1] = son.rstrip() + '…'
    return satirlar

def kaydet(c):
    b = io.BytesIO()
    c.convert('RGB').save(b, 'JPEG', quality=88, optimize=True)
    return b.getvalue()

# ── Maç kartı ─────────────────────────────────────────────────────────────
def mac_ozeti(m):
    """Kartta görünen her şey; özet (dosya adı) bundan."""
    bitti = m['status'] == 'finished' and m['sa'] is not None and m['sb'] is not None
    canli = m['status'] == 'running'
    tahmin = None
    if not bitti and m['pa'] is not None and m['pb'] is not None:
        pa = round(float(m['pa']) * 100)
        if 0 < pa < 100 and pa != 50:
            tahmin = pa
    tarih, saat = tr_tarih(m['saat']) if m['saat'] else ('', '')
    return {
        'v': KART_SURUM, 'oyun': m['oyun'], 'tier': m['tier'], 'etkinlik': m['etkinlik'],
        'a': [m['a_id'], m['a'], m['a_ac'], m['a_logo']], 'b': [m['b_id'], m['b'], m['b_ac'], m['b_logo']],
        'durum': 'bitti' if bitti else 'canli' if canli else 'ertelendi' if m['status'] == 'postponed' else 'yaklasan',
        'skor': [m['sa'], m['sb']] if (bitti or canli) and m['sa'] is not None else None,
        'tarih': tarih, 'saat': '' if bitti else saat,
        'tahmin': tahmin, 'verisiz': bool(m['verisiz']) and not bitti and tahmin is None,
    }

def mac_karti(o):
    c = zemin()
    d = ImageDraw.Draw(c, 'RGBA')
    tier = str(o['tier'] or '').strip().upper()[:1]
    durum_hap = {'canli': ('CANLI', CANLI), 'bitti': ('MAÇ SONUCU', YESIL), 'ertelendi': ('ERTELENDİ', (224, 162, 77))}
    sag = durum_hap.get(o['durum'])
    ust_satir(c, o['oyun'], *(sag if sag else ((f'{tier}-Tier', None) if tier in 'SAB' and tier else (None, None))))

    # Etkinlik adı
    etk, f_e = sigdir(d, o['etkinlik'] or '', 'SemiBold', (30, 28, 26, 24), W - 140)
    d.text((W / 2, 132), etk, font=f_e, fill=(203, 213, 225), anchor='mm')

    # Takımlar
    LB, ax, bx, ly = 168, 250, W - 250, 178
    for (tid, ad, ac, lg), cx in ((o['a'], ax), (o['b'], bx)):
        ad = temiz(ad)
        k = logo_kutusu(lg, ad, ac, LB, tid)
        c.paste(k, (cx - LB // 2, ly), k)
        s, f = sigdir(d, ad, 'Bold', (38, 34, 30), 400)
        if s.endswith('…') and ac and len(ac) <= 8:
            s, f = ac, F('Bold', 38)
        d.text((cx, ly + LB + 40), s, font=f, fill=INK, anchor='mm')

    # Orta: skor ya da VS
    orta_y = ly + LB // 2
    if o['skor']:
        sa, sb = o['skor']
        fs = F('Black', 104)
        d.text((W / 2, orta_y - 6), f'{sa} - {sb}', font=fs, fill=INK, anchor='mm')
        alt = o['tarih'] if o['durum'] == 'bitti' else 'Canlı skor feXt\'te'
        d.text((W / 2, orta_y + 70), alt, font=F('Medium', 24), fill=DIM, anchor='mm')
    else:
        d.text((W / 2, orta_y - 22), 'VS', font=F('Black', 76), fill=INK, anchor='mm')
        if o['tarih']:
            d.text((W / 2, orta_y + 44), o['tarih'], font=F('SemiBold', 26), fill=(203, 213, 225), anchor='mm')
        if o['saat'] and o['durum'] != 'ertelendi':
            d.text((W / 2, orta_y + 82), f"{o['saat']} TSİ", font=F('Medium', 24), fill=DIM, anchor='mm')

    # Fextopus satırı
    y = 470
    if o['tahmin'] is not None:
        pa = o['tahmin']; pb = 100 - pa
        x0, x1 = 250, W - 250
        d.rounded_rectangle([x0, y, x1, y + 14], 7, fill=(52, 62, 82))
        dolu = int((x1 - x0) * max(pa, pb) / 100)
        if pa >= pb:
            d.rounded_rectangle([x0, y, x0 + dolu, y + 14], 7, fill=MOR)
        else:
            d.rounded_rectangle([x1 - dolu, y, x1, y + 14], 7, fill=MOR)
        fb, fk = F('Bold', 34), F('SemiBold', 26)
        d.text((x0 - 24, y + 7), f'%{pa}', font=fb if pa >= pb else fk, fill=MOR if pa >= pb else MUTE, anchor='rm')
        d.text((x1 + 24, y + 7), f'%{pb}', font=fb if pb > pa else fk, fill=MOR if pb > pa else MUTE, anchor='lm')
        fx_metin = 'Fextopus tahmini'
    elif o['verisiz']:
        fx_metin = 'Fextopus: yeterli veri yok'
    else:
        fx_metin = None
    alt_satir(c)
    if fx_metin:
        fx = Image.open(YOL('assets', 'fextopus-icon.png')).convert('RGBA').resize((40, 40), Image.LANCZOS)
        c.paste(fx, (56, 567), fx)
        ImageDraw.Draw(c).text((108, 587), fx_metin, font=F('SemiBold', 24), fill=(216, 180, 254), anchor='lm')
    else:
        ImageDraw.Draw(c).text((56, 587), 'fextesports.com', font=F('SemiBold', 24), fill=DIM, anchor='lm')
    return c

# ── Haber kartı ───────────────────────────────────────────────────────────
def haber_ozeti(h):
    tur = h['content_type']
    etiket = HABER_ETIKETI.get(h['variant']) or HABER_ETIKETI.get(tur) or 'MAÇ SONUCU'
    a, b = temiz(h['team_a_name']), temiz(h['team_b_name'])
    return {
        'v': KART_SURUM, 'tur': tur, 'etiket': etiket, 'oyun': h['game_slug'],
        'baslik': temiz(h['title']), 'turnuva': '' if tur == 'transfer' else temiz(h['tournament_name']),
        'a': [a, h['team_a_logo']] if a else None, 'b': [b, h['team_b_logo']] if b else None,
        'hero': temiz(h['hero_score']), 'tarih': tr_tarih(h['created_at'])[0],
    }

def haber_karti(o):
    c = zemin()
    d = ImageDraw.Draw(c, 'RGBA')
    ust_satir(c, o['oyun'], o['etiket'], MOR)

    takimli = bool(o['a'] and o['b'])
    gen = 640 if takimli else W - 112
    # Başlık: 3 satıra sığan en büyük boy
    for boy in (56, 52, 48, 44, 40):
        f = F('ExtraBold', boy)
        satir = sar(d, o['baslik'], f, gen, 3)
        if not satir[-1].endswith('…'):
            break
    sat_h = int(boy * 1.2)
    blok = sat_h * len(satir)
    y0 = 300 - blok // 2 + (10 if o['turnuva'] else 0)
    if o['turnuva']:
        tn, ft = sigdir(d, o['turnuva'], 'SemiBold', (26, 24), gen)
        d.text((56, y0 - 30), tn, font=ft, fill=(216, 180, 254), anchor='ls')
    for i, s in enumerate(satir):
        d.text((56, y0 + i * sat_h), s, font=f, fill=INK, anchor='lt')

    if takimli:
        # Sağ panel: üstte iki logo + adlar, altta büyük skor / oyuncu adı.
        px0, px1, py0, py1 = 752, W - 56, 112, 520
        d.rounded_rectangle([px0, py0, px1, py1], 28, fill=(255, 255, 255, 10), outline=(255, 255, 255, 28), width=2)
        cx = (px0 + px1) // 2
        LB, ly = 112, 152
        if o['tur'] == 'tournament':
            # Turnuva özeti: team_a lider/şampiyon, team_b ikinci → "VS" yanıltır; tek büyük logo.
            ad, lg = o['a']
            k = logo_kutusu(lg, ad, None, 170)
            c.paste(k, (cx - 85, ly), k)
            s, fa = sigdir(d, ad, 'Bold', (36, 32, 28), px1 - px0 - 60)
            d.text((cx, 380), s, font=fa, fill=INK, anchor='mm')
            # Özet şampiyonluk da olabilir (finalden) aşama liderliği de: başlıktan oku, tahmin etme.
            bl = o['baslik'].casefold()
            alt = 'Şampiyon' if 'şampiyon' in bl else 'Aşamanın lideri' if 'lider' in bl else ''
            if alt:
                d.text((cx, 432), alt, font=F('SemiBold', 24), fill=(216, 180, 254), anchor='mm')
        else:
            for (ad, lg), lx in ((o['a'], px0 + 98), (o['b'], px1 - 98)):
                kisi = o['tur'] == 'transfer' and not lg and ad in YER_TUTUCU_TARAF
                k = logo_kutusu(lg, ad, None, LB, kisi=kisi)
                c.paste(k, (lx - LB // 2, ly), k)
                s, fa = sigdir(d, ad, 'SemiBold', (24, 22, 20, 18), 176)
                d.text((lx, ly + LB + 30), s, font=fa, fill=(226, 232, 240), anchor='mm')
            oy = ly + LB // 2
            if o['tur'] == 'transfer':
                d.line([(cx - 24, oy), (cx + 16, oy)], fill=INK, width=6)
                d.polygon([(cx + 28, oy), (cx + 10, oy - 15), (cx + 10, oy + 15)], fill=INK)
                alt = o['hero']
                if alt:
                    s, fa = sigdir(d, alt, 'ExtraBold', (52, 46, 40, 34), px1 - px0 - 60)
                    d.text((cx, 410), s, font=fa, fill=INK, anchor='mm')
                    d.text((cx, 462), 'Oyuncu', font=F('SemiBold', 22), fill=DIM, anchor='mm')
            else:
                m = re.search(r'(\d+)\s*[-:]\s*(\d+)', o['hero'])
                d.text((cx, 420), f'{m.group(1)} - {m.group(2)}' if m else 'VS',
                       font=F('Black', 84 if m else 64), fill=INK, anchor='mm')
    elif o['hero'] and o['tur'] == 'haftalik':
        d.text((56, y0 + blok + 30), o['hero'], font=F('Bold', 30), fill=(216, 180, 254), anchor='lt')

    alt_satir(c, o['tarih'])
    return c

# ── Veri ──────────────────────────────────────────────────────────────────
MAC_SQL = """
  SELECT m.id, m.status, m.team_a_score, m.team_b_score, m.scheduled_at,
         m.prediction_team_a, m.prediction_team_b, m.tahmin_verisiz_takimlar,
         ta.id, ta.name, ta.acronym, ta.logo_url, tb.id, tb.name, tb.acronym, tb.logo_url,
         t.name, t.tier, t.league_name, t.event_name, t.display_name, g.slug, m.kart_url
  FROM matches m
  JOIN teams ta ON ta.id = m.team_a_id
  JOIN teams tb ON tb.id = m.team_b_id
  LEFT JOIN tournaments t ON t.id = m.tournament_id
  LEFT JOIN games g ON g.id = m.game_id
  WHERE {kosul}
"""
# Dizine açık maç: bot HTML'i macDizinDisi + site haritası ile aynı kural.
MAC_PENCERE = """
  m.scheduled_at >= now() - interval '7 days' AND m.scheduled_at < now() + interval '14 days'
  AND m.status <> 'canceled'
  AND (upper(left(coalesce(t.tier, ''), 1)) IN ('S', 'A', 'B')
       OR ta.country_code = 'TR' OR tb.country_code = 'TR')
"""
HABER_SQL = """
  SELECT id, content_type, variant, game_slug, title, tournament_name,
         team_a_name, team_b_name, team_a_logo, team_b_logo, hero_score, created_at, kart_url
  FROM news_articles WHERE {kosul}
"""

def mac_satiri(r):
    return {
        'id': r[0], 'status': r[1], 'sa': r[2], 'sb': r[3], 'saat': r[4], 'pa': r[5], 'pb': r[6],
        'verisiz': r[7], 'a_id': r[8], 'a': r[9], 'a_ac': r[10], 'a_logo': r[11],
        'b_id': r[12], 'b': r[13], 'b_ac': r[14], 'b_logo': r[15],
        'etkinlik': etkinlik_adi(r[18], r[19], r[16], r[20]), 'tier': r[17], 'oyun': r[21], 'kart_url': r[22],
    }

def haber_satiri(r):
    k = ('id', 'content_type', 'variant', 'game_slug', 'title', 'tournament_name', 'team_a_name',
         'team_b_name', 'team_a_logo', 'team_b_logo', 'hero_score', 'created_at', 'kart_url')
    return dict(zip(k, r))

def ozet(o):
    return hashlib.sha1(json.dumps(o, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:10]

def herkese_acik(yol):
    return f'{SUPABASE_URL}/storage/v1/object/public/{KOVA}/{yol}'

def eski_yol(url):
    on = f'{SUPABASE_URL}/storage/v1/object/public/{KOVA}/'
    return url[len(on):] if url and url.startswith(on) else None

def yukle(sir, yol, veri, eski):
    q = {'yol': yol}
    if eski and eski != yol:
        q['eski'] = eski
    req = urllib.request.Request(
        f'{FONKSIYON}?{urllib.parse.urlencode(q)}', data=veri, method='POST',
        headers={'x-cron-secret': sir, 'Content-Type': 'image/jpeg'})
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise RuntimeError(f'durum {r.status}')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--kuru', action='store_true', help='yükleme/DB yazımı yok, dosyaya kaydet')
    ap.add_argument('--mac', type=int, action='append', default=[])
    ap.add_argument('--haber', action='append', default=[])
    ap.add_argument('--hepsi', action='store_true', help='özet aynı olsa da yeniden çiz')
    ar = ap.parse_args()

    with psycopg.connect(os.environ['DATABASE_URL']) as cn, cn.cursor() as k:
        if ar.mac or ar.haber:
            k.execute(MAC_SQL.format(kosul='m.id = ANY(%s)'), (ar.mac,))
            maclar = [mac_satiri(r) for r in k.fetchall()]
            k.execute(HABER_SQL.format(kosul='id::text = ANY(%s)'), (ar.haber,))
        else:
            k.execute(MAC_SQL.format(kosul=MAC_PENCERE))
            maclar = [mac_satiri(r) for r in k.fetchall()]
            k.execute(HABER_SQL.format(kosul="created_at >= now() - interval '7 days'"))
        haberler = [haber_satiri(r) for r in k.fetchall()]
        sir = None
        if not ar.kuru:
            k.execute("SELECT decrypted_secret FROM vault.decrypted_secrets WHERE name = 'push_cron_secret'")
            r = k.fetchone()
            sir = r and r[0]
            if not sir:
                print('HATA: Vault push_cron_secret okunamadi')
                return 1

    isler = []   # (tablo, id, klasör, özet sözlüğü, çizici, mevcut url)
    for m in maclar:
        isler.append(('matches', m['id'], f"mac/{m['id']}", mac_ozeti(m), mac_karti, m['kart_url']))
    for h in haberler:
        isler.append(('news_articles', h['id'], f"haber/{h['id']}", haber_ozeti(h), haber_karti, h['kart_url']))

    cikti = YOL('cikti', 'kart')
    basarili = hatali = 0

    def hata(tablo, e):
        nonlocal hatali
        hatali += 1
        # Hata metni loga girmez (public repo); yalnız türü.
        print(f'  ! kart uretilemedi: {tablo} ({type(e).__name__})')

    # Çizim sırayla (Pillow), yükleme 6 paralel: sıralı yükleme + kart başına bağlantı
    # ilk dolumda dakikalar sürüyordu. DB yazımı tek autocommit bağlantıdan,
    # kart başına ayrı işlem: biri düşerse ötekiler kalır.
    with ThreadPoolExecutor(max_workers=6) as havuz, \
            psycopg.connect(os.environ['DATABASE_URL'], autocommit=True) as yaz:
        bekleyen = {}
        for tablo, kid, onek, o, cizici, mevcut in isler:
            yol = f'{onek}-{ozet(o)}.jpg'
            if not ar.hepsi and not ar.kuru and mevcut == herkese_acik(yol):
                continue
            try:
                veri = kaydet(cizici(o))
            except Exception as e:
                hata(tablo, e)
                continue
            if ar.kuru:
                os.makedirs(cikti, exist_ok=True)
                with open(os.path.join(cikti, yol.replace('/', '_')), 'wb') as f:
                    f.write(veri)
                basarili += 1
                continue
            bekleyen[havuz.submit(yukle, sir, yol, veri, eski_yol(mevcut))] = (tablo, kid, yol)
        for is_ in as_completed(bekleyen):
            tablo, kid, yol = bekleyen[is_]
            try:
                is_.result()
                yaz.execute(f'UPDATE {tablo} SET kart_url = %s WHERE id = %s', (herkese_acik(yol), kid))
                basarili += 1
            except Exception as e:
                hata(tablo, e)
    if ar.kuru:
        print(f'kuru: {basarili} kart -> {cikti}')
    elif hatali and not basarili:
        print('HATA: hicbir kart yuklenemedi')
        return 1
    else:
        print('Paylasim kartlari guncel.')
    return 0

if __name__ == '__main__':
    sys.exit(main())
