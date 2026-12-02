# -*- coding: utf-8 -*-
"""feXt — Fextopus Maç Radarı: oyun başına günlük S/A maç videosu (1080x1920).

Kullanım:  python radar.py [YYYY-AA-GG]   (varsayılan: bugün)

Logo kuralları:
  1. social/elle/<takim_id>.png varsa O kullanılır (elle tamamlanan logolar)
  2. Yoksa DB'deki logo_url indirilir ve social/onbellek/ altında önbelleğe alınır
  3. Logonun ortalama parlaklığı ölçülür; KOYU ise beyaza çevrilir, değilse
     rengine dokunulmaz. (2118 logonun yalnızca 399'u lightmode — hepsini
     körlemesine siluete çevirmek renkli logoları bozuyordu.)
  4. Logo hiç yoksa takım baş harfleri daire içinde çizilir
"""
import json, os, re, subprocess, sys, unicodedata, urllib.request
from datetime import datetime, timedelta, timezone
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import psycopg

# Repo koku neresi olursa olsun calissin: her yol BU dosyaya gore cozulur.
BASE  = os.path.dirname(os.path.abspath(__file__))
YOL   = lambda *p: os.path.join(BASE, *p)
CIKTI = os.environ.get('RADAR_CIKTI') or YOL('cikti')

# Yerelde backend/.env, CI'da dogrudan ortam degiskeni kullanilir.
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE, '..', 'backend', '.env'))
except Exception:
    pass

def ffmpeg_yolu():
    """Once imageio-ffmpeg'in tasidigi statik ikili (yerel ve CI ayni surumu
    kullansin diye), yoksa sistemdeki ffmpeg.

    NOT: GitHub ubuntu-latest runner'inda ffmpeg KURULU DEGIL -- 2026-09-02'de
    bu varsayim yuzunden is patladi. Bu yuzden imageio-ffmpeg artik
    requirements.txt'te zorunlu bagimlilik.
    """
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        import shutil
        exe = shutil.which('ffmpeg')
        if exe:
            return exe
        raise RuntimeError('ffmpeg bulunamadi: imageio-ffmpeg kurulu degil ve sistemde ffmpeg yok')
W, H, FPS, SEC = 1080, 1920, 30, 6
N = FPS * SEC
BG, INK, MUTED, FAINT, MOR, MOR_D, GRI = (11,15,25),(240,243,248),(139,148,166),(104,113,133),(167,139,250),(124,58,237),(52,62,82)
FD = YOL('fonts') + os.sep
_f = lambda n, s: ImageFont.truetype(FD+n, s)
AY = {1:'Ocak',2:'Şubat',3:'Mart',4:'Nisan',5:'Mayıs',6:'Haziran',7:'Temmuz',
      8:'Ağustos',9:'Eylül',10:'Ekim',11:'Kasım',12:'Aralık'}
OYUN = {'valorant':('VALORANT','#FF4655'), 'cs-go':('COUNTER-STRIKE 2','#F0A500'),
        'cs2':('COUNTER-STRIKE 2','#F0A500'), 'lol':('LEAGUE OF LEGENDS','#C89B3C'),
        'league-of-legends':('LEAGUE OF LEGENDS','#C89B3C'), 'dota2':('DOTA 2','#9d2226')}
IKON = {'VALORANT':'valorant','COUNTER-STRIKE 2':'cs2','LEAGUE OF LEGENDS':'lol','DOTA 2':'dota2'}
hx = lambda s: tuple(int(s[i:i+2],16) for i in (1,3,5))

# ── Veri ──────────────────────────────────────────────────────────────────
# Radar dışı tutulan etkinlikler (kurucu kararı, 24 Eyl). Champions'ın kendi
# grup videoları var (social/champions.py); aynı maçlar radara da girince günün
# diğer oyunlardaki maçları arada kaynıyordu. 12 Ekim'de boşaltıldı: Champions
# videoları sürdürülmedi, maçları yine radarda.
HARIC_ETKINLIKLER = []

def gunun_maclari(gun):
    sql = """
      SELECT m.id, ta.id, ta.name, ta.acronym, ta.logo_url,
                    tb.id, tb.name, tb.acronym, tb.logo_url,
             m.prediction_team_a, m.prediction_team_b, m.scheduled_at,
             t.name, t.tier, g.slug, g.name, t.league_name, t.event_name,
             m.tahmin_verisiz_takimlar
      FROM matches m
      JOIN tournaments t ON t.id = m.tournament_id
      JOIN games g       ON g.id = m.game_id
      JOIN teams ta ON ta.id = m.team_a_id
      JOIN teams tb ON tb.id = m.team_b_id
      WHERE UPPER(LEFT(COALESCE(t.tier,''),1)) IN ('S','A')
        AND m.scheduled_at >= %s AND m.scheduled_at < %s
        AND (m.prediction_team_a IS NOT NULL OR m.tahmin_verisiz_takimlar IS NOT NULL)
        AND COALESCE(t.event_name,'') <> ALL(%s)
      ORDER BY m.scheduled_at
    """
    bas = datetime.combine(gun, datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=3)
    with psycopg.connect(os.environ['DATABASE_URL']) as cn, cn.cursor() as c:
        c.execute(sql, (bas, bas + timedelta(days=1), HARIC_ETKINLIKLER))
        satir = c.fetchall()
    gruplar = {}
    for r in satir:
        etiket, renk = OYUN.get(r[14], (r[15].upper(), '#a78bfa'))
        gruplar.setdefault((etiket, renk), []).append({
            'a_id': r[1], 'a': r[2], 'a_ac': r[3], 'a_logo': r[4],
            'b_id': r[5], 'b': r[6], 'b_ac': r[7], 'b_logo': r[8],
            # pa None = Fextopus tahmin yazmadı: S/A'da <10 maçlı takım (predict.py)
            'pa': None if r[9] is None else float(r[9]),
            'pb': None if r[10] is None else float(r[10]), 'saat': r[11], 'tur': r[12],
            'verisiz': [ad for tid, ad in ((r[1], r[2]), (r[5], r[6])) if tid in (r[18] or [])],
            'etkinlik': etkinlik_adi(r[16], r[17]),
            'lig': r[16], 'etk_ham': r[17],
            'oyun': etiket, 'ikon': IKON.get(etiket),
        })
    return gruplar

def etkinlik_adi(lig, etkinlik):
    """PandaScore adı parçalı verir: lig (VCT) + etkinlik (Champions 2026) + sahne
    (Group C). t.name yalnız sahnedir ve tek başına bir şey anlatmaz. Site
    middleware'indeki turnuvaAdi() ile aynı birleştirme: etkinlik ligle
    başlıyorsa lig tekrar edilmez."""
    if not etkinlik:
        return None
    if lig and not etkinlik.casefold().startswith(lig.casefold()):
        return f'{lig} {etkinlik}'
    return etkinlik

def tek_etkinlik(maclar):
    """Videodaki bütün maçlar aynı etkinliktense onun adı, değilse None."""
    adlar = {m['etkinlik'] for m in maclar}
    return adlar.pop() if len(adlar) == 1 else None

def sonraki_sa_gunu(gun, ufuk=14):
    """Maçsız günün e-postası için: `gun`den sonraki ilk S/A maç günü ve maç sayısı.

    gunun_maclari ile AYNI filtreler (iki takım belli + tahmin var ya da yeterli veri yok + radar dışı
    etkinlikler hariç) — yoksa e-posta "17 Eylül'de 2 maç" deyip radar o gün
    yine boş çıkabilirdi.
    """
    sql = """
      SELECT (m.scheduled_at AT TIME ZONE 'Europe/Istanbul')::date AS gun, COUNT(*)
      FROM matches m
      JOIN tournaments t ON t.id = m.tournament_id
      JOIN teams ta ON ta.id = m.team_a_id
      JOIN teams tb ON tb.id = m.team_b_id
      WHERE UPPER(LEFT(COALESCE(t.tier,''),1)) IN ('S','A')
        AND m.scheduled_at >= %s AND m.scheduled_at < %s
        AND (m.prediction_team_a IS NOT NULL OR m.tahmin_verisiz_takimlar IS NOT NULL)
        AND COALESCE(t.event_name,'') <> ALL(%s)
      GROUP BY 1 ORDER BY 1 LIMIT 1
    """
    bas = datetime.combine(gun + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc) - timedelta(hours=3)
    with psycopg.connect(os.environ['DATABASE_URL']) as cn, cn.cursor() as c:
        c.execute(sql, (bas, bas + timedelta(days=ufuk), HARIC_ETKINLIKLER))
        return c.fetchone()

# ── Logo ──────────────────────────────────────────────────────────────────
_cache = {}
def logo(tid, url, ad, ac, box):
    k = (tid, box)
    if k in _cache: return _cache[k]
    im = None
    elle = YOL('elle', f'{tid}.png')
    yol = elle if os.path.exists(elle) else YOL('onbellek', f'{tid}.png')
    if not os.path.exists(yol) and url:
        try:
            os.makedirs(YOL('onbellek'), exist_ok=True)
            req = urllib.request.Request(url, headers={'User-Agent':'feXt/1.0'})
            with urllib.request.urlopen(req, timeout=20) as r, open(yol,'wb') as f:
                f.write(r.read())
        except Exception: yol = None
    if yol and os.path.exists(yol):
        try: im = Image.open(yol).convert('RGBA')
        except Exception: im = None
    if im is not None:
        a = im.split()[-1]
        bb = a.getbbox()
        if bb: im = im.crop(bb); a = im.split()[-1]
        # Beyazlatma kurali: SADECE parlakliga bakmak YANLIS.
        # Sentinels'in kirmizisi (206,0,55) parlaklik olarak 68 -> "koyu" sanilip
        # beyazlatiliyordu ve logo beyaz bir kutuya donusuyordu. Oysa doygun bir
        # renk, koyu zeminde gayet gorunur; beyazlatilmasi gereken sey RENKSIZ
        # koyu cizimdir (siyah/gri artwork, "lightmode" varyantlari).
        # Dogru olcut: DUSUK DOYGUNLUK **ve** DUSUK PARLAKLIK.
        hsv = im.convert('RGB').convert('HSV')
        sk = list(hsv.split()[1].getdata())      # doygunluk
        vk = list(hsv.split()[2].getdata())      # parlaklik
        ak = list(a.getdata())
        ts = tv = say = 0
        for sv, vv, alf in zip(sk, vk, ak):
            if alf > 40: ts += sv; tv += vv; say += 1
        doygunluk = (ts/say) if say else 255
        parlaklik = (tv/say) if say else 255
        # elle/ klasöründeki logolar koyu zemin için ELLE hazırlanmıştır → dokunma.
        # (15 Eyl: EDward Gaming'in siyah daire + beyaz yazılı logosu bu kuralla
        # düz beyaz bir diske dönüşüyordu.)
        if yol != elle and doygunluk < 60 and parlaklik < 95:
            im = Image.merge('RGBA', (Image.new('L', im.size, 236),)*3 + (a,))
        # Kaynak cizim hedef boyuttan kucukse buyutulur; basit sekiller buna
        # iyi dayanir, detayli/yazili logolar bulaniklasir -> log'a dusur ki
        # cron ciktisinda fark edilsin.
        if max(im.size) < box * 0.9:
            print(f'    ! dusuk cozunurluklu logo: takim {tid} ({im.width}x{im.height} -> {box}px)')
        sc = min(box/im.width, box/im.height)
        im = im.resize((max(1,int(im.width*sc)), max(1,int(im.height*sc))), Image.LANCZOS)
    else:
        # Logo yok -> bas harfler
        im = Image.new('RGBA', (box, box), (0,0,0,0))
        d = ImageDraw.Draw(im)
        d.ellipse([0,0,box-1,box-1], fill=(28,34,48,255), outline=(58,68,90,255), width=2)
        h = (ac or ''.join(w[0] for w in ad.split()[:2]) or ad[:2]).upper()[:3]
        f = _f('Inter-SemiBold.ttf', int(box*0.36))
        d.text(((box-d.textlength(h,font=f))/2, box*0.30), h, font=f, fill=(150,160,180,255))
    _cache[k] = im
    return im

# ── Çizim ─────────────────────────────────────────────────────────────────
f_eye  = _f('Inter-SemiBold.ttf', 34)
f_date = _f('Inter-Regular.ttf', 30)
f_tag  = _f('Inter-Regular.ttf', 30)
f_foot = _f('Inter-Regular.ttf', 27)
f_site = _f('Inter-SemiBold.ttf', 34)

def sol(renk, a):
    a = max(0.0, min(1.0, a))
    return tuple(int(BG[i] + (renk[i]-BG[i])*a) for i in range(3))

def ort(d, y, t, f, c):
    d.text(((W - d.textlength(t, font=f))/2, y), t, font=f, fill=c)

MARKA = Image.open(YOL('assets', 'logo-yatay-seffaf.png')).convert('RGBA')
MARKA = MARKA.resize((int(MARKA.width*74/MARKA.height), 74), Image.LANCZOS)

def kare(oyun, renk, maclar, gun, ilerleme=1.0, glow=1.0, zoom=1.0, parca=None):
    """ilerleme 0..1 — satırlar sırayla belirir, yüzdeler sayarak dolar."""
    c = Image.new('RGB', (W, H), BG)
    if glow > 0:
        g = Image.new('RGB', (W,H), BG)
        ImageDraw.Draw(g).ellipse([W//2-620, 520, W//2+620, 1620], fill=MOR_D)
        c = Image.blend(c, g.filter(ImageFilter.GaussianBlur(280)), 0.16*glow)
    d = ImageDraw.Draw(c)
    R = hx(renk)

    # ── Başlık ────────────────────────────────────────────────────────
    # "FEXTOPUS MAÇ RADARI" ilk kez gören için hiçbir şey ifade etmiyordu;
    # üstelik yüzdelerin NE olduğu hiçbir yerde yazmıyordu ("bu oranlar ne?").
    # Artık: ne olduğu (günün maçları) + hangi oyun/gün + yüzdenin tanımı.
    ik = IKON.get(oyun)
    # Birleşik videoda tek bir oyun ikonu yok; o zaman ikonun yeri boş
    # kalmasın diye başlık bloğu yukarı çekilir.
    top_y = 120 if ik else 190
    if ik and os.path.exists(YOL('assets','oyun',f'{ik}.png')):
        gi = Image.open(YOL('assets','oyun',f'{ik}.png')).convert('RGBA')
        gi = gi.resize((int(gi.width*72/gi.height), 72), Image.LANCZOS)
        c.paste(gi, ((W-gi.width)//2, top_y), gi)
    ort(d, top_y+96,  'GÜNÜN MAÇLARI', _f('Inter-Bold.ttf', 52), sol(INK, 1))
    # Tüm maçlar tek etkinliktense (ör. VCT Champions 2026) oyun adı yerine o yazılır:
    # büyük turnuva en güçlü kanca, eskiden videonun hiçbir yerinde geçmiyordu (15 Eyl).
    alt_baslik = f'{oyun} · {gun.day} {AY[gun.month]}'
    etk = tek_etkinlik(maclar)
    if etk:
        aday = f'{etk} · {gun.day} {AY[gun.month]}'
        if d.textlength(aday, font=f_eye) <= W - 120:
            alt_baslik = aday
    if parca:  # aynı günün birden çok parçası: "1/2"
        alt_baslik = f'{alt_baslik} · {parca}'
    ort(d, top_y+166, alt_baslik, f_eye, sol(R, 1))
    # Fextopus imzasi: maskot ikonu + "Fextopus'un tahminleri"
    # (Ahtapot emojisi DEGIL -- markanin kendi maskot gorseli kullanilir.)
    imza = "Fextopus'un tahminleri"
    gen_metin = d.textlength(imza, font=f_date)
    ikon_h = 40
    fx = None
    if os.path.exists(YOL('assets','fextopus-icon.png')):
        fx = Image.open(YOL('assets','fextopus-icon.png')).convert('RGBA')
        fx = fx.resize((int(fx.width*ikon_h/fx.height), ikon_h), Image.LANCZOS)
    toplam = gen_metin + (fx.width + 14 if fx else 0)
    sx = (W - toplam)/2
    if fx:
        c.paste(fx, (int(sx), top_y+226), fx)
        sx += fx.width + 14
    d.text((sx, top_y+232), imza, font=f_date, fill=sol(MUTED, 1))

    # Satırlar — az maç varken GERILMEZ, blok dikeyde ORTALANIR.
    # Önceden yükseklik alana bölünüyordu; 1 maçlı günde tek satır 226px
    # kalıp altında ~870px boşluk bırakıyordu.
    n = len(maclar)
    ust, alt = 512, 1608
    alan = alt - ust
    yuk = min(216, max(158, alan // max(1, n)))
    ust = ust + max(0, (alan - yuk*n)) // 2          # bloğu ortala
    # Türk takımlı maç satırı hafif bir panelle ayrışır, sırası DEĞİŞMEZ (saat
    # sırası korunur). Kurucu kararı (24 Eki): ayrı renk değil, zeminden bir ton
    # açık.
    turk_satir = [_turk_mac(m) for m in maclar]
    for i, m in enumerate(maclar):
        gec = max(0.0, min(1.0, ilerleme*n - i*0.55))
        gec = 1 - (1-gec)**3
        if gec <= 0.01: continue
        y = ust + i*yuk
        kay = int((1-gec)*26)
        if turk_satir[i]:
            # Beyaz, düşük alfa: altındaki mor ışıması da açılır, düz yama gibi durmaz.
            # n <= MAKS_SATIR olduğundan yuk >= 182; panel 170px'te kalır. Yanlar 24px:
            # takım adı 214px'e kadar uzayabiliyor (x=31..245), 64px'te taşıyordu.
            pn = Image.new('RGBA', (W, 172), (0,0,0,0))
            ImageDraw.Draw(pn).rounded_rectangle([24, 0, W-24, 170], 28,
                fill=(255,255,255,int(11*gec)), outline=(255,255,255,int(24*gec)), width=2)
            c.paste(pn, (0, y+kay), pn)
        tahminli = m['pa'] is not None
        pa = round(m['pa']*100) if tahminli else 50
        pb = 100 - pa
        fav_a = pa >= pb
        favp  = max(pa, pb)
        gos   = int(favp*gec)

        lg_a = logo(m['a_id'], m['a_logo'], m['a'], m['a_ac'], 84)
        lg_b = logo(m['b_id'], m['b_logo'], m['b'], m['b_ac'], 84)
        for lg, cx in ((lg_a, 138), (lg_b, W-138)):
            t = lg.copy(); t.putalpha(t.split()[-1].point(lambda v: int(v*gec)))
            c.paste(t, (cx-t.width//2, y+kay+18), t)

        # Uzun isimde kirpma yerine KISALTMA: taraftar zaten "IG", "NIP", "VKS"
        # diye biliyor; "Invictus Gam..." hem cirkin hem daha az taniniyor.
        f_ad = _f('Inter-SemiBold.ttf', 30)
        for ad, ac, cx in ((m['a'], m['a_ac'], 138), (m['b'], m['b_ac'], W-138)):
            s = ad
            if d.textlength(s, font=f_ad) > 214:
                s = ac if ac and len(ac) <= 6 else (ad[:11].rstrip()+'…')
            d.text((cx - d.textlength(s, font=f_ad)/2, y+kay+118), s, font=f_ad, fill=sol(INK, gec*.92))

        # Orta: bar + yüzdeler
        x0, x1 = 250, W-250
        by = y + kay + 62
        d.rounded_rectangle([x0, by, x1, by+16], 8, fill=sol(GRI, gec))
        f_p, f_s = _f('Inter-Bold.ttf', 46), _f('Inter-Regular.ttf', 34)
        if not tahminli:
            # 50/50 çizilmez: iki takım eşit gibi okunur, yeni takım zayıf da olabilir
            ort(d, by-50, 'Yeterli veri yok', f_s, sol(FAINT, gec))
        else:
            dolu = int((x1-x0) * (gos/100))
            if fav_a:
                if dolu > 3: d.rounded_rectangle([x0, by, x0+dolu, by+16], 8, fill=sol(MOR, gec))
            else:
                if dolu > 3: d.rounded_rectangle([x1-dolu, by, x1, by+16], 8, fill=sol(MOR, gec))
            sa, sb = (f'%{gos}', f'%{100-gos}') if fav_a else (f'%{100-gos}', f'%{gos}')
            d.text((x0, by-58), sa, font=f_p if fav_a else f_s, fill=sol(MOR if fav_a else FAINT, gec))
            d.text((x1-d.textlength(sb, font=f_p if not fav_a else f_s), by-58), sb,
                   font=f_p if not fav_a else f_s, fill=sol(MOR if not fav_a else FAINT, gec))
        st = (m['saat'] + timedelta(hours=3)).strftime('%H:%M')
        # Birleşik videoda satırın hangi oyuna ait olduğu görünmeli
        oik = m.get('ikon')
        if oik and os.path.exists(YOL('assets','oyun',f'{oik}.png')):
            gi = Image.open(YOL('assets','oyun',f'{oik}.png')).convert('RGBA')
            gi = gi.resize((int(gi.width*26/gi.height), 26), Image.LANCZOS)
            gi.putalpha(gi.split()[-1].point(lambda v: int(v*gec*.85)))
            gw = gi.width + 10
            tw = d.textlength(st, font=f_foot)
            sx = (W - (gw + tw)) / 2
            c.paste(gi, (int(sx), by+32), gi)
            d.text((sx+gw, by+30), st, font=f_foot, fill=sol(FAINT, gec*.8))
        else:
            ort(d, by+30, st, f_foot, sol(FAINT, gec*.8))
        # Panelin altına/üstüne denk gelen ayırıcı çizgi paneli kesiyordu → çizilmez
        if i < n-1 and not (turk_satir[i] or turk_satir[i+1]):
            d.line([(180, y+yuk-6), (W-180, y+yuk-6)], fill=(24,30,42), width=2)

    d.line([(110, 1710), (W-110, 1710)], fill=(30,37,52), width=2)
    c.paste(MARKA, (110, 1748), MARKA)
    # Site adresi + hesap adı (19 Eyl, kurucu kararı): TikTok açıklama ve bio
    # linklerini tıklatmıyor; izleyenin siteye ulaşmasının tek yolu adresi görmek.
    site, hesap = 'fextesports.com', '@fextesports'
    d.text((W-110-d.textlength(site, font=f_site), 1744), site, font=f_site, fill=sol(INK, .92))
    d.text((W-110-d.textlength(hesap, font=f_tag), 1790), hesap, font=f_tag, fill=FAINT)

    if zoom != 1.0:
        nw, nh = int(W*zoom), int(H*zoom)
        c = c.resize((nw,nh), Image.LANCZOS).crop(((nw-W)//2,(nh-H)//2,(nw-W)//2+W,(nh-H)//2+H))
    return c

# ── Paylaşım metni ────────────────────────────────────────────────────────
# Her gün aynı metni yazmak paylaşımı öldürür. Kanca GÜNÜN VERİSİNDEN
# üretilir: önce Türk takımı, sonra en emin tahmin, sonra en dengeli maç.
# Türk takımları TEK KAYNAKTAN: turk_takimlar görünümü (backend/sql/turk_takimlar.sql;
# country_code='TR' + kadroda ≥3 TR oyuncu + elle istisna). 24 Eki'ye kadar burada bir
# ad listesi vardı ve parça eşleşme yapıyordu: Partizan Sangal, Danimarkalı BBL,
# Copenhagen Wolves da "Türk" sayılıyordu.
_TURK = None

def turk_takimlar():
    """(id kümesi, ad kümesi) — süreç başına bir kez okunur."""
    global _TURK
    if _TURK is None:
        with psycopg.connect(os.environ['DATABASE_URL']) as cn:
            satir = cn.execute('SELECT t.id, t.name FROM turk_takimlar k '
                               'JOIN teams t ON t.id = k.team_id').fetchall()
        _TURK = ({r[0] for r in satir}, {(r[1] or '').casefold().strip() for r in satir})
    return _TURK

def _turk_mu(ad=None, tid=None):
    """ID varsa ID'ye bakar; yoksa TAM ad eşleşmesi (parça eşleşme yanlış pozitif üretiyordu)."""
    ids, adlar = turk_takimlar()
    if tid is not None:
        return tid in ids
    return (ad or '').casefold().strip() in adlar

def _turk_mac(m):
    return _turk_mu(tid=m['a_id']) or _turk_mu(tid=m['b_id'])

def paylasim_metni(oyun, maclar, gun):
    """Videonun yanına konacak hazır açıklama."""
    n = len(maclar)
    # En emin ve en dengeli maçları bul (yalnız tahminli maçlar; pa None = yeterli veri yok)
    tahminli = [m for m in maclar if m['pa'] is not None]
    def favp(m):
        pa = round(m['pa']*100)
        return max(pa, 100-pa)
    en_emin = max(tahminli, key=favp) if tahminli else None
    en_dengeli = min(tahminli, key=favp) if tahminli else None
    def verisiz_cumle(m):
        return f"Fextopus bu maçta tahmin vermiyor: {' ve '.join(m['verisiz'])} için yeterli maç geçmişi yok."
    def taraflar(m):
        pa = round(m['pa']*100)
        return (m['a'], pa) if pa >= 100-pa else (m['b'], 100-pa)

    # Kanca sırası: Türk takımı > çok emin tahmin > dengeli maç
    turk = next((m for m in maclar if _turk_mac(m)), None)
    if turk:
        ad = turk['a'] if _turk_mu(tid=turk['a_id']) else turk['b']
        rakip = turk['b'] if ad == turk['a'] else turk['a']
        saat = (turk['saat'] + timedelta(hours=3)).strftime('%H:%M')
        if turk['pa'] is None:
            kanca = f"{ad} bugün {saat}'te {rakip} karşısında. {verisiz_cumle(turk)}"
        else:
            pa = round(turk['pa']*100)
            p_turk = pa if ad == turk['a'] else 100 - pa
            kanca = f"{ad} bugün {saat}'te {rakip} karşısında. Fextopus'un tahmini: {ad} %{p_turk}."
    elif n == 1:
        # Tek maçlı günde "en dengeli/en emin maç" karşılaştırması anlamsızdı;
        # kurucu metni her seferinde elle düzeltiyordu (24 Eki).
        m = maclar[0]
        saat = (m['saat'] + timedelta(hours=3)).strftime('%H:%M')
        if m['pa'] is None:
            kanca = f"Bugün tek maç var: {m['a']} - {m['b']}, saat {saat}. {verisiz_cumle(m)}"
        else:
            ad, p = taraflar(m)
            kanca = (f"Bugün tek maç var: {m['a']} - {m['b']}, saat {saat}. "
                     f"Fextopus'un tahmini: {ad} %{p}.")
    elif not tahminli:
        kanca = f"Bugün {n} maç var. Fextopus'ta bu maçlar için yeterli veri yok."
    elif favp(en_emin) >= 72:
        ad, p = taraflar(en_emin)
        kanca = f"Fextopus'un bugün en emin olduğu maç: {ad} %{p}."
    else:
        # Yüzdeler takımların YAZILDIĞI SIRAYLA: önceden favorinin oranı hep önce
        # yazılıyordu → "Team Liquid - Paper Rex (%57 - %43)" (favori Paper Rex'ti).
        pa = round(en_dengeli['pa']*100)
        kanca = (f'Bugünün en dengeli maçı: {en_dengeli["a"]} - {en_dengeli["b"]} '
                 f'(%{pa} - %{100-pa}). Fextopus bile kararsız.')

    etk = tek_etkinlik(maclar)
    ozet = (f"{etk}: {n} maç. Tahminler Fextopus'tan — " if etk
            else f"{n} maç, hepsi S/A seviye. Tahminler Fextopus'tan — ")

    return '\n'.join([
        kanca, '',
        ozet + 'en güvendiği maçlarda %75 isabetli.', '',
        "Tümü fextesports.com'da, link profilde.", '',
        ' '.join(hashtagler(maclar)),
    ])

# ── Hashtag'ler ───────────────────────────────────────────────────────────
# Eskiden yalnız #espor + oyun etiketiydi; günün takımları hiç geçmiyordu (29 Eki,
# kurucu: "Aurora maçı varsa #aurora kesin olsun"). Instagram ve TikTok en fazla 5
# etikete izin veriyor (30 Eki) → ilk 5, önem sırasıyla:
#   Türk takımları (en fazla 3, saat sırası) → oyun → #espor → etkinlik → diğer takımlar.
# Türk takımı üçle sınırlı: 5'i birden yerse oyun etiketi hiç girmezdi.
OYUN_ETIKETI = {'VALORANT': '#valorant', 'COUNTER-STRIKE 2': '#cs2',
                'LEAGUE OF LEGENDS': '#leagueoflegends', 'DOTA 2': '#dota2'}
MAKS_ETIKET = 5
MAKS_TURK_ETIKET = 3
MAKS_UZUNLUK = 24
# Takım adının sonundaki kurum eki etikete girmez: "Aurora Gaming" → #aurora.
# Kalan kök 5 harften kısaysa ad bütün kalır: "FUT Esports" → #futesports (#fut
# FIFA'yla karışır), "G2 Esports" → #g2esports. 24 karakteri aşan etiket atılır
# (#thunderpickworldchampionship2026 kimse yazmaz).
_EK_RE = re.compile(r'(\s+(esports?|e-sports?|gaming|club|team|gg))+$', re.I)
_TR_ASCII = str.maketrans('çğıİöşüÇĞÖŞÜ', 'cgiiosuCGOSU')

def _etiket(metin):
    """'Eternal Fire' → '#eternalfire'. Türkçe harf ASCII'ye (aranan yazım), işaretler atılır."""
    t = unicodedata.normalize('NFKD', (metin or '').translate(_TR_ASCII))
    t = ''.join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r'[^0-9a-z]', '', t.lower())
    return f'#{t}' if 2 <= len(t) <= MAKS_UZUNLUK else None

def takim_etiketi(ad):
    kok = _EK_RE.sub('', (ad or '').strip())
    return _etiket(kok if len(re.sub(r'\W', '', kok)) >= 5 else ad)

def etkinlik_etiketi(m):
    """Etkinliğin aranan kısa adı: VCT/VCL alt ligiyle (#vctchampions, #vctemea), yalnız
    yıldan oluşan etkinlik ligle birlikte (#worlds2026, #msi2026), gerisi lig adı (#pglmasters)."""
    lig, etk = (m.get('lig') or '').strip(), (m.get('etk_ham') or '').strip()
    if not lig:
        return None
    if re.fullmatch(r'\d{4}', etk):
        return _etiket(lig + etk)
    if lig.upper() in ('VCT', 'VCL') and etk:
        return _etiket(lig + re.split(r'[\s:]+', etk)[0])
    return _etiket(lig)

def _tekil(etiketler):
    sonuc = []
    for t in etiketler:
        if t and t not in sonuc:
            sonuc.append(t)
    return sonuc

def hashtagler(maclar):
    turk, diger = [], []
    for m in maclar:
        for ad, tid in ((m['a'], m['a_id']), (m['b'], m['b_id'])):
            (turk if _turk_mu(tid=tid) else diger).append(takim_etiketi(ad))
    turk = _tekil(turk)
    sira = turk[:MAKS_TURK_ETIKET]
    # Oyunlar maç sırasıyla (alfabetik değil): 5 sınırında kesilen, günün ilk oyunu olmasın
    sira += [OYUN_ETIKETI.get(m['oyun']) for m in maclar]
    sira += ['#espor']
    sira += [etkinlik_etiketi(m) for m in maclar]
    sira += diger + turk[MAKS_TURK_ETIKET:]   # yer kalırsa
    return _tekil(sira)[:MAKS_ETIKET]

def uret(oyun, renk, maclar, gun, dosya, parca=None):
    exe = ffmpeg_yolu()
    pr = subprocess.Popen([exe,'-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}','-r',str(FPS),
        '-i','-','-f','lavfi','-i','anullsrc=r=44100:cl=stereo','-shortest',
        '-c:v','libx264','-pix_fmt','yuv420p','-crf','20','-c:a','aac','-b:a','64k',
        '-movflags','+faststart', dosya],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for i in range(N):
        t = i/(N-1)
        pr.stdin.write(kare(oyun, renk, maclar, gun,
                            ilerleme=min(1.0, t/0.62), glow=1.0, zoom=1.0+0.03*t,
                            parca=parca).tobytes())
    pr.stdin.close(); pr.wait()
    # Videonun yanina hazir paylasim metni
    with open(os.path.splitext(dosya)[0] + '.txt', 'w', encoding='utf-8') as f:
        f.write(paylasim_metni(oyun, maclar, gun))
    print(f'  {dosya}  ({os.path.getsize(dosya)//1024} KB, {len(maclar)} maç)')

# Bir oyunun KENDI videosunu hak etmesi icin gereken maç sayısı.
# Altında kalanlar tek bir "GÜNÜN MAÇLARI" videosunda birleştirilir —
# 1-2 maçlık ayrı videolar ekranın yarısını boş bırakıyordu.
TEK_BASINA_ESIK = 4
# Bir videoya sığan en fazla satır: alan 1096px, satır en az 158px → 6.
# 19 Eyl'e kadar sınır YOKTU: 11 maçlı günlerde son satırlar ekran dışına taşıyor,
# 9. satır alt bilgi logosunun üstüne biniyordu (2 Ağustos LoL, 11 maç).
MAKS_SATIR = 6
KISA_AD = {'VALORANT': 'VALORANT', 'COUNTER-STRIKE 2': 'CS2', 'LEAGUE OF LEGENDS': 'LoL', 'DOTA 2': 'DOTA 2'}

def _saat(m):
    return m['saat']

def parcala(maclar, maks=MAKS_SATIR):
    """Saat sırasıyla DENGELİ parçalar: 11 → 6+5, 7 → 4+3 (6+1 değil)."""
    maclar = sorted(maclar, key=_saat)
    adet = -(-len(maclar) // maks)
    boy = -(-len(maclar) // adet)
    return [maclar[i:i + boy] for i in range(0, len(maclar), boy)]

def video_plani(gruplar):
    """Günün maçlarını videolara böler (kurucu kararı, 19 Eyl).

    - Toplam ≤ MAKS_SATIR → TEK video (4+1 gibi günler artık iki video olmaz).
    - Fazlaysa ≥ TEK_BASINA_ESIK maçlı her oyun kendi videosu (gerekirse dengeli
      parçalar), kalanlar birleşik videoda.
    - Tek maçlık video çıkmaz: tek maç artarsa yeri olan videoya eklenir.
    Dönen liste: [(baslik, renk, maclar, dosya_eki, parca)]
    """
    renkler = {oyun: renk for (oyun, renk) in gruplar}
    tum = [m for v in gruplar.values() for m in v]
    if len(tum) <= MAKS_SATIR:
        videolar = [sorted(tum, key=_saat)]
    else:
        videolar, kalan = [], []
        for maclar in gruplar.values():
            if len(maclar) >= TEK_BASINA_ESIK:
                videolar += parcala(maclar)
            else:
                kalan += maclar
        if len(kalan) == 1:
            yer = min((p for p in videolar if len(p) < MAKS_SATIR), key=len, default=None)
            if yer is not None:
                yer.append(kalan.pop())
                yer.sort(key=_saat)
            else:  # bütün videolar dolu → birinden bir maç al, kalan iki maç olsun
                kalan.append(max(videolar, key=len).pop())
        if kalan:
            videolar += parcala(kalan)
    videolar.sort(key=lambda p: _saat(p[0]))

    plan = []
    for maclar in videolar:
        oyunlar = sorted({m['oyun'] for m in maclar})
        if len(oyunlar) == 1:
            baslik, renk, ek = oyunlar[0], renkler[oyunlar[0]], IKON.get(oyunlar[0], 'x')
        else:
            baslik, renk, ek = ' · '.join(KISA_AD.get(o, o) for o in oyunlar), '#a78bfa', 'gunun-maclari'
        plan.append([baslik, renk, maclar, ek, None])
    # Aynı dosya adına düşen parçaları numarala: "1/2", "2/2"
    for ek in {p[3] for p in plan}:
        ayni = [p for p in plan if p[3] == ek]
        if len(ayni) > 1:
            for i, p in enumerate(ayni, 1):
                p[3], p[4] = f'{ek}-{i}', f'{i}/{len(ayni)}'
    return [tuple(p) for p in plan]

if __name__ == '__main__':
    gun = datetime.strptime(sys.argv[1], '%Y-%m-%d').date() if len(sys.argv) > 1 else datetime.now().date()
    gruplar = gunun_maclari(gun)
    if not gruplar:
        print(f'{gun}: S/A maç yok — video üretilmedi.')
        # Kurucu kararı (13 Eyl): maçsız günde alt seviye maçlarla video YOK, ama
        # sessiz de kalma — gonder.py bu notla "video yok" e-postası atar.
        # Eskiden hiçbir şey gelmiyordu ve radar bozulmuş gibi görünüyordu.
        os.makedirs(CIKTI, exist_ok=True)
        sonraki = sonraki_sa_gunu(gun)
        if sonraki:
            not_ = f'Siradaki S/A mac gunu: {sonraki[0].day} {AY[sonraki[0].month]} ({sonraki[1]} mac).'
        else:
            not_ = ('Onumuzdeki 14 gunde kayitli S/A mac yok. '
                    'PandaScore maclari tarih yaklastikca ekliyor; liste degisebilir.')
        with open(os.path.join(CIKTI, 'bos-gun.txt'), 'w', encoding='utf-8') as f:
            f.write(not_ + '\n')
        print(not_)
        sys.exit(0)
    os.makedirs(CIKTI, exist_ok=True)

    plan = video_plani(gruplar)
    toplam = sum(len(v) for v in gruplar.values())
    print(f'{gun} | {toplam} mac, {len(gruplar)} oyun -> {len(plan)} video: '
          + ', '.join(f'{b} ({len(m)})' for b, _, m, _, _ in plan))

    for baslik, renk, maclar, ek, parca in plan:
        uret(baslik, renk, maclar, gun, os.path.join(CIKTI, f'{gun}-{ek}.mp4'), parca=parca)
