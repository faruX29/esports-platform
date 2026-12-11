"""
Kural tabanlı olgu doğrulayıcı (bitirme projesi prototipi).

Dolgu denetimi (dolgu_bul) metnin ÜSLUBUNA bakar. Bu modül İÇERİĞE bakar: haberdeki
skor, harita sayısı, yüzde, K/D/A, tarih/saat, seri, takım adı, sürpriz/elenme/şampiyonluk
iddialarını, haberin üretildiği bilgi notuyla (FactSheetBuilder çıktısı) karşılaştırır.

Akış:
    olgular = bilgi_notunu_ayristir(not_metni)
    bulgular = denetle(makale, olgular, bilinen_takimlar)

Bulgu ağırlığı:
    "kesin"   → bilgi notuyla çelişiyor ya da notta karşılığı yok (cümle düşürülmeli /
                yeniden yazdırılmalı)
    "supheli" → türetilmiş ya da bağlama bağlı (ör. iki yüzdenin farkı); insan bakmalı

Bilerek dışarıda: yazıyla yazılmış skor ("iki sıfır"), anlam düzeyinde çelişki
("rakibini ezdi" + 2-1). Ölçümde ayrı satır olarak raporlanır.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Optional

_AYLAR = ('ocak', 'şubat', 'mart', 'nisan', 'mayıs', 'haziran', 'temmuz',
          'ağustos', 'eylül', 'ekim', 'kasım', 'aralık')
_GUNLER = ('pazartesi', 'salı', 'çarşamba', 'perşembe', 'cuma', 'cumartesi', 'pazar')
_SAYI_SOZ = {'bir': 1, 'tek': 1, 'iki': 2, 'üç': 3, 'dört': 4, 'beş': 5, 'altı': 6,
             'yedi': 7, 'sekiz': 8, 'dokuz': 9, 'on': 10}
_SIRA_SOZ = {'ilk': 1, 'birinci': 1, 'ikinci': 2, 'üçüncü': 3, 'dördüncü': 4,
             'beşinci': 5, 'son': None}


def _kucuk(s: str) -> str:
    return str(s or '').replace('İ', 'i').replace('I', 'ı').lower()


def _sayi(s: str) -> Optional[int]:
    s = _kucuk(s)
    if s.isdigit():
        return int(s)
    return _SAYI_SOZ.get(s)


# ── Veri yapıları ─────────────────────────────────────────────────────────────

@dataclass
class Olgular:
    tur: str = ''                      # ozet | onizleme | turnuva | transfer
    takimlar: set[str] = field(default_factory=set)
    galip: Optional[str] = None
    maglup: Optional[str] = None
    skorlar: set[tuple[int, int]] = field(default_factory=set)   # sırasız: (büyük, küçük)
    ana_skor: Optional[tuple[int, int]] = None                    # (galip, mağlup)
    kayitlar: dict[str, tuple[int, int]] = field(default_factory=dict)   # takım → (G, M)
    harita: Optional[int] = None
    yuzdeler: set[int] = field(default_factory=set)
    tahmin: dict[str, int] = field(default_factory=dict)          # takım → %
    favori: Optional[str] = None
    tahmin_yok: bool = False
    surpriz: bool = False
    kdalar: set[tuple[int, int, int]] = field(default_factory=set)
    oyuncular: dict[str, tuple[int, int, int]] = field(default_factory=dict)  # nick → (K, D, A)
    oldurme: set[int] = field(default_factory=set)
    olum: set[int] = field(default_factory=set)
    asist: set[int] = field(default_factory=set)
    tarihler: set[tuple[int, int, int]] = field(default_factory=set)   # (gün, ay, yıl)
    saatler: set[str] = field(default_factory=set)
    form: dict[str, list[str]] = field(default_factory=dict)          # takım → ['G','M',...] yeniden eskiye
    gercek_final: bool = False
    sampiyon: Optional[str] = None
    neden_bilinmiyor: bool = False
    sayilar: set[int] = field(default_factory=set)                    # notta geçen her sayı
    oyun: Optional[str] = None
    turnuva: str = ''


@dataclass
class Bulgu:
    tur: str
    ifade: str
    neden: str
    agirlik: str = 'kesin'
    alan: str = ''          # title | summary | paragraphs[i]

    def __str__(self) -> str:
        return f"[{self.agirlik}] {self.tur}: «{self.ifade}» → {self.neden}"


# ── 1) Bilgi notunu ayrıştır ──────────────────────────────────────────────────

_SKOR_NOT_RE = re.compile(r'(?<![\d/])(\d{1,2})\s*-\s*(\d{1,2})(?![\d/])')
_GM_RE = re.compile(r'(\d+)G-(\d+)M')


def bilgi_notunu_ayristir(metin: str) -> Olgular:
    o = Olgular()
    satirlar = [s.strip() for s in str(metin or '').splitlines() if s.strip()]
    if not satirlar:
        return o
    bas = satirlar[0]
    o.tur = {'MAÇ ÖZET RAPORU': 'ozet', 'MAÇ ÖNİZLEME RAPORU': 'onizleme',
             'TURNUVA SONUÇ RAPORU': 'turnuva', 'TRANSFER RAPORU': 'transfer'}.get(bas, '')

    for s in satirlar[1:]:
        anahtar, _, deger = s.partition(':')
        deger = deger.strip()

        if anahtar in ('Turnuva', 'Aşama'):
            o.turnuva = re.sub(r'\s*\[.*\]$', '', deger)
        elif anahtar == 'Oyun':
            o.oyun = deger
        elif anahtar == 'Eşleşme':
            for t in deger.split(' vs '):
                o.takimlar.add(t.strip())
        elif anahtar == 'Galip':
            m = re.match(r'(.+?) \| Mağlup: (.+?) \| Skor \(galip-mağlup\): (\d+)-(\d+)', deger)
            if m:
                o.galip, o.maglup = m.group(1), m.group(2)
                o.takimlar |= {o.galip, o.maglup}
                o.ana_skor = (int(m.group(3)), int(m.group(4)))
        elif anahtar == 'Harita sayısı':
            o.harita = int(deger.split('|')[0])
        elif anahtar.startswith('Fextopus'):
            if 'yok' in deger and '%' not in deger:
                o.tahmin_yok = True
            for ad, p in re.findall(r'([^,()|]+?) %(\d+)', deger):
                ad = ad.replace('tahmin ', '').strip()
                o.tahmin[ad] = int(p)
            fm = re.match(r'([^(]+?) \(tahmin', deger)
            if anahtar == 'Fextopus favorisi' and fm:
                o.favori = fm.group(1).strip()
            elif len(o.tahmin) == 2 and len(set(o.tahmin.values())) == 2:
                o.favori = max(o.tahmin, key=o.tahmin.get)
        elif s.startswith('⚠️ SÜRPRİZ'):
            o.surpriz = True
        elif anahtar == 'Öne çıkan oyuncular (K/D/A)':
            for parca in deger.split(' | '):
                km = re.search(r'(\d+)/(\d+)/(\d+)', parca)
                if km:
                    k, d, a = map(int, km.groups())
                    o.kdalar.add((k, d, a))
                    nick = re.split(r' [(\[]| \d', parca.strip(), maxsplit=1)[0].strip()
                    if nick:
                        o.oyuncular[nick] = (k, d, a)
                    o.oldurme.add(k); o.olum.add(d); o.asist.add(a)
                tm = re.search(r'\(([^)]+)\)', parca)
                if tm:
                    o.takimlar.add(tm.group(1))
        elif anahtar == 'Turnuva içi kayıt':
            for ad, g, mm in re.findall(r'([^|]+?) (\d+)G-(\d+)M', deger):
                o.takimlar.add(ad.strip())
                o.kayitlar[ad.strip()] = (int(g), int(mm))
                o.skorlar.add(tuple(sorted((int(g), int(mm)), reverse=True)))
        elif anahtar == 'Form':
            fm = re.match(r'(.+?) son (\d+) maç', deger)
            sira = re.search(r'En YENİDEN en ESKİYE: ([^.]+)\.', deger)
            if fm:
                ad = fm.group(1).strip()
                o.takimlar.add(ad)
                if sira:
                    o.form[ad] = ['G' if x.strip() == 'galibiyet' else
                                  'M' if x.strip() == 'mağlubiyet' else 'B'
                                  for x in sira.group(1).split(',')]
        elif anahtar == 'Tarih':
            dm = re.match(r'(\d{1,2}) (\w+) (\d{4})', deger)
            if dm and _kucuk(dm.group(2)) in _AYLAR:
                o.tarihler.add((int(dm.group(1)), _AYLAR.index(_kucuk(dm.group(2))) + 1, int(dm.group(3))))
            sm = re.search(r'(\d{2}:\d{2})', deger)
            if sm:
                o.saatler.add(sm.group(1))
        elif anahtar == 'Aşama tipi':
            o.gercek_final = 'gerçek şampiyon' in deger
        elif anahtar in ('Şampiyon', 'Aşama lideri'):
            for parca in s.split(' | '):
                k, _, v = parca.partition(':')
                v = v.strip()
                if k.strip() in ('Şampiyon', 'Aşama lideri', 'Finalist', 'İkinci'):
                    o.takimlar.add(v)
                if k.strip() == 'Şampiyon':
                    o.sampiyon = v
                if 'skoru' in k:
                    a, b = map(int, v.split('-'))
                    o.skorlar.add(tuple(sorted((a, b), reverse=True)))
                    if k.strip() == 'Final skoru':
                        o.ana_skor = (max(a, b), min(a, b))
                if k.strip() in ('Şampiyon',):
                    o.galip = v
                if k.strip() == 'Finalist':
                    o.maglup = v
        elif anahtar.startswith('Puan durumu'):
            for ad, g, mm in re.findall(r'([^|]+?) \((\d+)-(\d+)\)', deger):
                o.takimlar.add(ad.strip())
                o.kayitlar[ad.strip()] = (int(g), int(mm))
                o.skorlar.add(tuple(sorted((int(g), int(mm)), reverse=True)))
        elif anahtar == 'Öne çıkan sonuç':
            nm = re.match(r'(.+?) (\d+)-(\d+) (.+)', deger)
            if nm:
                o.takimlar |= {nm.group(1).strip(), nm.group(4).strip()}
                o.skorlar.add(tuple(sorted((int(nm.group(2)), int(nm.group(3))), reverse=True)))
        elif anahtar == 'Hareket':
            o.neden_bilinmiyor = 'BİLİNMİYOR' in deger or 'UYDURMA' in deger
            for ad in re.findall(r'^(.+?) (?:güncel kadrosunda|kadrosuna)', deger):
                o.takimlar.add(ad.strip())
            tm = re.match(r'(.+?) → (.+?) TRANSFER', deger)
            if tm:
                o.takimlar |= {tm.group(1).strip(), tm.group(2).strip()}

    if o.ana_skor:
        o.skorlar.add(tuple(sorted(o.ana_skor, reverse=True)))
    o.yuzdeler = {int(x) for x in re.findall(r'%(\d+)', metin)}
    o.yuzdeler |= {int(x) for x in re.findall(r'HS%(\d+)', metin)}
    o.sayilar = {int(x) for x in re.findall(r'\d+', metin)}
    o.takimlar.discard('')
    return o


# ── 2) Makaledeki iddiaları denetle ──────────────────────────────────────────

_SKOR_RE = re.compile(r"(?<![\d/%.,:])(\d{1,2})\s*[-–]\s*(\d{1,2})(?![\d/])|(?<![\d:])\b(\d)\s*:\s*(\d)\b(?![\d:])")
_HARITA_RE = re.compile(r"\b(\d|bir|tek|iki|üç|dört|beş)\s+harita", re.IGNORECASE)
_HARITA_SIRA_RE = re.compile(r"\b(ilk|birinci|ikinci|üçüncü|dördüncü|beşinci)\s+harita", re.IGNORECASE)
_HARITA_OLUMSUZ_RE = re.compile(r"^\W*\w*\s*(gerek kalmadan|oynanmadan|gitmeden|uzamadan|ihtiyaç duymadan)")
_YUZDE_RE = re.compile(r"%\s?(\d{1,3})|yüzde\s+(\d{1,3})", re.IGNORECASE)
_KDA_RE = re.compile(r"\b(\d{1,3})/(\d{1,3})/(\d{1,3})\b")
_STAT_RE = re.compile(r"\b(\d{1,3})\s+(kill|öldürme|leş|frag|ölüm|death|asist|assist)", re.IGNORECASE)
_TARIH_RE = re.compile(r"\b(\d{1,2})\s+(" + "|".join(a.capitalize() for a in _AYLAR) + r")(?:\s+(\d{4}))?")
_SAAT_RE = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
_GUN_RE = re.compile(r"\b(" + "|".join(_GUNLER) + r")\b")
_GORELI_RE = re.compile(r"\b(bugün|yarın|dün|bu akşam|bu gece|bu hafta sonu)\b")
_SERI_RE = re.compile(r"\b(?:üst üste|art arda|peş peşe)\s+(\d+|iki|üç|dört|beş|altı|yedi)\s+"
                      r"(?:maç(?:ı|ını|ta)?\s+)?(galibiyet|zafer|kazan|yenilgi|mağlubiyet|kaybet)")
_SON_N_RE = re.compile(r"\bson\s+(\d+|üç|dört|beş|altı|yedi)\s+maç\w*\s+(\d+|bir|iki|üç|dört|beş|altı|yedi)"
                       r"\s+(galibiyet|zafer|yenilgi|mağlubiyet)")
_SURPRIZ_RE = re.compile(r"sürpriz|\bşok\b|şok edi|beklenmedik|kimsenin beklemediği|ters köşe|devirdi|dev avc")
_ELENME_RE = re.compile(r"\belen(di|erek|mesi|en|miş)\b|veda et|tur atla|bir üst tura|finale (?:yüksel|kal|çık|adını)|"
                        r"yarı finale|çeyrek finale|playofflara kal|playoff bileti|bileti(?:ni)? (?:aldı|kaptı)|"
                        r"yolun sonu|turnuvadan çekil")
_SAMPIYON_RE = re.compile(r"şampiyon|kupayı|kupaya uzan|zirveye yerleşti")
_FAVORI_RE = re.compile(r"favori")
_FAVORI_KARSI_RE = re.compile(r"değil|rağmen|karşı|yenen|deviren|mağlup eden|geride bırakan|kaybetti|yenildi|"
                              r"karşısında|alt eden|devirdi|"
                              r"favorisin[ie]|favorisiyle")   # "X, Fextopus'un favorisini yendi": favori rakip
_TRANSFER_NEDEN_RE = re.compile(r"serbest bırak|yedeğe al|yedek kulübe|emekli|bonservis|bedel|milyon|"
                                r"sözleşme(?:si)? (?:sona|bitti|feshed|uzat)|anlaş(?:tı|ma sağla)|imza")
_OYUN_ESKI_RE = re.compile(r"\bCS\s?:?\s?GO\b|\bCS-GO\b", re.IGNORECASE)
_MAC_FIILI_RE = re.compile(r"yendi|yenerek|kazand|geçti|mağlup|galip|seriyi|serisi|skorla|üstünlük|aldı|bitirdi|yenildi|kaybett")
_KAYIT_RE = re.compile(r"kayıt|kaydı|kaydını|puan durumu|tablo|\bG-|grubu|grupta|lider|ikinci oldu|sırada")
_YAZI_SKOR_RE = re.compile(r"\b(iki|üç)\s*(?:-\s*)?(?:ye|e|ya|a)?\s+(sıfır|bir|iki)\b(?=[^.]*?(?:sona|bitti|bitir|kazan|yen|skor|seri|galip))")
_TEMIZ_RE = re.compile(r"tek (?:bir )?harita (?:bile|dahi) (?:verme|kaybetme|bırakma)|hiç harita (?:verme|kaybetme)|harita kaybetmeden|temiz bir galibiyet")
_GALIBIYET_ISIM_RE = re.compile(r"\b(galibiyet|zafer|kazandığı|kazanması|üstünlüğü)")
_HARITA_DUZEYI_RE = re.compile(r"harita|raund|round|map\b|tabanca|pistol")
_KAZANDI_RE = re.compile(r"kazandı|yendi|mağlup etti|galip geldi|zafer(?:i|ini)? (?:aldı|kazandı)|geçti")


def _cumleler(metin: str) -> list[str]:
    return [c for c in re.split(r'(?<=[.!?])\s+', metin) if c.strip()]


def _alanlar(makale: dict) -> list[tuple[str, str]]:
    out = [('title', makale.get('title') or ''), ('summary', makale.get('summary') or '')]
    for i, p in enumerate(makale.get('paragraphs') or []):
        out.append((f'paragraphs[{i}]', p))
    return out


def _gecen_takimlar(cumle: str, takimlar: Iterable[str]) -> list[str]:
    return [t for t in takimlar if t and re.search(r'(?<![\w])' + re.escape(t) + r'(?![\w])', cumle)]


_YUZDE_ALT = r"(?:%\s?(\d{1,3})|yüzde\s+(\d{1,3}))"
# Ad + (ek) + (için) + yüzde: "FURIA'ya %31", "Spirit'i %78", "G2 için %24", "Team Heretics %62"
_AD_EKI = r"(?:['’]?(?:n?[ıiuü]n|y?[ıiuü]|y?[ae]|n[ae]))?(?:\s+için)?\s*:?\s*"
# Yüzde + favori öbeği + ad. Sıfat cümleciği ("favori gösterdiği FURIA'yı") adı her halde niteler;
# "favorisi X" yalnız yalın X'te (ekli X nesnedir: "%65 favorisi Legacy'yi yendi" belirsiz).
# "favorisi olarak X'i" bağ DEĞİL: özne favoridir ("G2, %65 favorisi olarak Legacy'yi yendi").
_FAV_ONCE = r"(?:['’]?l[ıiuü]k)?\s+(?:(?:oranla|oranında|ihtimalle|şansla)\s+)?"
_FAV_SIFAT = r"(?:favori(?:si)?\s+(?:gösterdiği|gösterilen|olan)|favorisi\s+olan)\s+"


def _yuzde_baglari(cumle: str, takimlar: Iterable[str]) -> list[tuple[str, int]]:
    """Cümlede açık dil bağıyla bir takıma bağlanan Fextopus yüzdeleri: [(takım, yüzde)]."""
    out = []
    for t in takimlar:
        if not t:
            continue
        ad = re.escape(t)
        desenler = (
            r"(?<![\w])" + ad + _AD_EKI + _YUZDE_ALT,
            _YUZDE_ALT + _FAV_ONCE + _FAV_SIFAT + ad + r"(?![\w])",
            _YUZDE_ALT + _FAV_ONCE + r"favorisi\s+" + ad + r"(?![\w'’])",
        )
        for d in desenler:
            for m in re.finditer(d, cumle):
                out.append((t, int(m.group(1) or m.group(2))))
    return out


def _seri_uzunlugu(form: list[str], sonuc: str) -> int:
    n = 0
    for r in form:
        if r != sonuc:
            break
        n += 1
    return n


def denetle(makale: dict, o: Olgular, bilinen_takimlar: Iterable[str] = ()) -> list[Bulgu]:
    """Makaleyi olgulara karşı denetler. `bilinen_takimlar`: aynı oyunun takım adları
    (üretimde teams tablosundan); notta olmayan biri haberde geçerse uydurma rakiptir."""
    bulgular: list[Bulgu] = []
    yabanci_takimlar = [t for t in bilinen_takimlar
                        if t not in o.takimlar
                        and not any(t in n or n in t for n in o.takimlar)
                        and t not in o.turnuva]

    def ekle(tur, ifade, neden, agirlik='kesin', alan=''):
        bulgular.append(Bulgu(tur, ifade, neden, agirlik, alan))

    for alan, metin in _alanlar(makale):
        for cumle in _cumleler(metin):
            k = _kucuk(cumle)
            # Konumlar korunsun diye adlar aynı uzunlukta boşlukla örtülür
            turnuvasiz = cumle.replace(o.turnuva, ' ' * len(o.turnuva)) if o.turnuva else cumle
            takimsiz = turnuvasiz
            for t in sorted(o.takimlar, key=len, reverse=True):
                takimsiz = takimsiz.replace(t, ' ' * len(t))   # "T1", "Gen.G" vb. sayı sanılmasın

            # Skor
            mac_cumlesi = bool(_MAC_FIILI_RE.search(k)) and not _KAYIT_RE.search(k)
            for m in _SKOR_RE.finditer(takimsiz):
                a, b = (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(3)), int(m.group(4)))
                ifade, sirasiz = m.group(0), tuple(sorted((a, b), reverse=True))
                if o.tur == 'onizleme' and sirasiz not in o.skorlar:
                    ekle('skor', ifade, 'maç henüz oynanmadı; önizlemede skor olamaz', alan=alan)
                    continue
                if sirasiz not in o.skorlar:
                    ekle('skor', ifade, f'notta böyle bir skor yok (notta: {sorted(o.skorlar)})', alan=alan)
                    continue
                # Maç sonucu anlatan cümlede skor, kayıt/puan tablosundan değil maçın kendisinden olmalı
                # ("EF, FURIA'yı 3-1 yendi": 3-1 EF'in turnuva kaydı, maç 2-1).
                if mac_cumlesi and o.ana_skor and sirasiz != o.ana_skor and (
                        o.galip in cumle or (o.maglup or '\0') in cumle):
                    ekle('skor', ifade, f'maçın skoru {o.ana_skor[0]}-{o.ana_skor[1]}; bu sayı başka bir kayıttan',
                         alan=alan)
                    continue
                if a == b:
                    continue
                gp = turnuvasiz.find(o.galip) if o.galip else -1
                mp = turnuvasiz.find(o.maglup) if o.maglup else -1
                # "Galip, mağlubu X-Y yendi": galip önce anılıyorsa skor da galip önce yazılır
                if o.ana_skor and sirasiz == o.ana_skor and (a, b) == o.ana_skor[::-1] \
                        and gp != -1 and gp < m.start() and (mp == -1 or mp > gp):
                    ekle('skor_sirasi', ifade, f'{o.galip} önce anılmış, skor ters yazılmış '
                         f'({o.ana_skor[0]}-{o.ana_skor[1]} olmalı)', alan=alan)
                    continue
                # Kayıt sırası: tek takım anılıyor ve onun G-M kaydı ters yazılmışsa
                anilan = [t for t in o.kayitlar if t in cumle]
                if len(anilan) == 1 and (b, a) == o.kayitlar[anilan[0]] and (a, b) != o.kayitlar[anilan[0]] \
                        and not mac_cumlesi:
                    g_, m_ = o.kayitlar[anilan[0]]
                    ekle('skor_sirasi', ifade, f'{anilan[0]} kaydı {g_}-{m_} (galibiyet-mağlubiyet)', alan=alan)

            # Galip yanlış takım: "FURIA'nın 2-1'lik galibiyeti" (FURIA kaybetti). Yalnız mağlup
            # anılıyorsa ve cümle harita/raund düzeyinde değilse. Maçın skoru da geçiyorsa kesin.
            if o.tur == 'ozet' and o.galip and o.maglup and _gecen_takimlar(cumle, o.takimlar) == [o.maglup] \
                    and not _HARITA_DUZEYI_RE.search(k):
                ek = re.search(re.escape(o.maglup) + r"['’]?(?:n?[ıiuü]n)\b[^.]{0,40}?" + _GALIBIYET_ISIM_RE.pattern,
                               cumle)
                fiil = re.search(re.escape(o.maglup) + r"\b[^.]{0,40}?\b(kazandı|galip geldi|zafer(?:i|ini)? aldı)",
                                 cumle)
                beklenti = re.search(r"serisi|bekle|öngör|tahmin|favori|şans|umu|olası|ihtimal|-?(?:ar|er|ır|ir)sa\b|"
                                     r"önceki|geçen|son \d|daha önce", k)
                # Turnuva kaydı ("kaydı 0 galibiyet, 2 mağlubiyet", "2 galibiyet, 1 mağlubiyetlik
                # kayıtlarını") maçın galibini söylemez.
                kayit = re.search(r"kayıt|kaydı|galibiyet-mağlubiyet|"
                                  r"\b(?:\d+|sıfır|bir|iki|üç|dört|beş)\s+(?:galibiyet|zafer)", k)
                if not beklenti and not kayit and(ek or (fiil and not re.search(r"kaybet|yenil|mağlup", k))):
                    skorlu = any(tuple(sorted((int(x.group(1) or x.group(3)), int(x.group(2) or x.group(4))),
                                              reverse=True)) == o.ana_skor for x in _SKOR_RE.finditer(takimsiz))
                    ekle('galip', (ek or fiil).group(0), f'maçı {o.galip} kazandı, {o.maglup} değil',
                         'kesin' if skorlu else 'supheli', alan)

            # Yazıyla skor ("iki sıfır", "ikiye bir")
            for m in _YAZI_SKOR_RE.finditer(k):
                a, b = _sayi(m.group(1)), _SAYI_SOZ.get(m.group(2), 0 if m.group(2) == 'sıfır' else None)
                if a is None or b is None:
                    continue
                if tuple(sorted((a, b), reverse=True)) not in o.skorlar:
                    ekle('skor', m.group(0), 'yazıyla yazılmış skor notta yok', alan=alan)

            # "Tek harita bile vermedi" ancak mağlup 0 harita aldıysa doğru
            if _TEMIZ_RE.search(k) and o.ana_skor and o.ana_skor[1] != 0:
                ekle('anlam', _TEMIZ_RE.search(k).group(0),
                     f'skor {o.ana_skor[0]}-{o.ana_skor[1]}: mağlup harita aldı', alan=alan)

            # Harita sayısı
            if o.harita:
                for m in _HARITA_RE.finditer(cumle):
                    n = _sayi(m.group(1))
                    if re.match(r"\w*\s+(?:bile|dahi)", cumle[m.end():]):
                        continue
                    # Fark ("tek haritalık farkla"): skor farkına eşit olmalı
                    if re.match(r"l[ıiuü]k\s+fark", cumle[m.end():]):
                        if n is not None and o.ana_skor and n != o.ana_skor[0] - o.ana_skor[1]:
                            ekle('harita', m.group(0), f'skor {o.ana_skor[0]}-{o.ana_skor[1]}: fark '
                                 f'{o.ana_skor[0] - o.ana_skor[1]} harita', alan=alan)
                        continue
                    # Seri biçimi ("üç harita üzerinden oynanacak", "beş haritalık seride"): 2-0 biten
                    # Bo3 da "üç haritalık"tır; yalnız biçim oynanandan küçükse çelişki.
                    if re.match(r"(?:l[ıiuü]k\b|\s+üzerinden)", cumle[m.end():]):
                        if n is not None and n < o.harita:
                            ekle('harita', m.group(0), f'{o.harita} harita oynandı, seri {n} haritalık olamaz',
                                 alan=alan)
                        continue
                    if n is not None and n != o.harita and not (o.ana_skor and n in o.ana_skor):
                        ekle('harita', m.group(0), f'notta harita sayısı {o.harita}', alan=alan)
                for m in _HARITA_SIRA_RE.finditer(cumle):
                    n = _SIRA_SOZ.get(_kucuk(m.group(1)))
                    sonrasi = cumle[m.end():m.end() + 40]
                    if n and n > o.harita and not _HARITA_OLUMSUZ_RE.search(_kucuk(sonrasi)):
                        ekle('harita', m.group(0), f'yalnız {o.harita} harita oynandı', alan=alan)

            # Yüzde
            for m in _YUZDE_RE.finditer(cumle):
                p = int(m.group(1) or m.group(2))
                if p in o.yuzdeler:
                    continue
                vals = list(o.tahmin.values())
                if len(vals) == 2 and p == abs(vals[0] - vals[1]):
                    ekle('yuzde', m.group(0), 'notta yok, iki tahminin farkı (türetilmiş)', 'supheli', alan)
                else:
                    ekle('yuzde', m.group(0), f'notta böyle bir oran yok (notta: {sorted(o.yuzdeler)})', alan=alan)

            # Fextopus yüzdesi doğru takıma mı yazılmış ("FURIA'ya %31"). Yüzde yalnız açık dil
            # bağıyla takıma bağlanır (_yuzde_baglari); bağ yoksa yorum yapılmaz. Eski kural cümleyi
            # virgülden bölüp parçadaki tek takıma yazıyordu: Türkçede özne virgülden önce geldiği
            # için ("G2, %65 favorisi olarak Legacy'yi yendi") gerçek haberlerde hep yanlış alarmdı.
            if len(o.tahmin) == 2 and len(set(o.tahmin.values())) == 2:
                for takim, p in _yuzde_baglari(turnuvasiz, o.tahmin.keys()):
                    if p in o.tahmin.values() and o.tahmin[takim] != p:
                        ekle('yuzde_takim', f'%{p}', f'Fextopus {takim} için %{o.tahmin[takim]} verdi', alan=alan)

            # K/D/A ve tek istatistik
            for m in _KDA_RE.finditer(cumle):
                if tuple(map(int, m.groups())) not in o.kdalar:
                    ekle('kda', m.group(0), 'notta böyle bir K/D/A yok', alan=alan)
            # Oyuncu ↔ istatistik: cümlede tek oyuncu anılıyorsa K/D/A onunki olmalı
            anilan_oyuncu = _gecen_takimlar(cumle, o.oyuncular.keys())
            if len(anilan_oyuncu) == 1:
                ad = anilan_oyuncu[0]
                for m in _KDA_RE.finditer(cumle):
                    kda = tuple(map(int, m.groups()))
                    if kda in o.kdalar and kda != o.oyuncular[ad]:
                        ekle('oyuncu_kda', m.group(0), f'bu K/D/A {ad} değil; {ad}: '
                             + '/'.join(map(str, o.oyuncular[ad])), alan=alan)
                for m in _STAT_RE.finditer(cumle):
                    n, tur = int(m.group(1)), _kucuk(m.group(2))
                    sira = 0 if tur in ('kill', 'öldürme', 'leş', 'frag') else 1 if tur in ('ölüm', 'death') else 2
                    hav = (o.oldurme, o.olum, o.asist)[sira]
                    if n in hav and n != o.oyuncular[ad][sira]:
                        ekle('oyuncu_kda', m.group(0), f'bu değer {ad} oyuncusunun değil', alan=alan)

            for m in _STAT_RE.finditer(cumle):
                n, tur = int(m.group(1)), _kucuk(m.group(2))
                havuz = (o.oldurme if tur in ('kill', 'öldürme', 'leş', 'frag')
                         else o.olum if tur in ('ölüm', 'death') else o.asist)
                if n not in havuz:
                    ekle('istatistik', m.group(0), 'notta böyle bir oyuncu değeri yok', alan=alan)

            # Tarih / gün adı / saat
            for m in _TARIH_RE.finditer(turnuvasiz):
                g, ay = int(m.group(1)), _AYLAR.index(_kucuk(m.group(2))) + 1
                if not any(g == t[0] and ay == t[1] for t in o.tarihler):
                    ekle('tarih', m.group(0), 'notta bu tarih yok' if o.tarihler else 'notta tarih yok', alan=alan)
            for m in _GUN_RE.finditer(k):
                dogru = {_GUNLER[date(y, a, g).weekday()] for g, a, y in o.tarihler}
                if m.group(1) not in dogru:
                    ekle('gun', m.group(0), f'maç günü: {", ".join(dogru) or "notta yok"}', alan=alan)
            for m in _GORELI_RE.finditer(k):
                ekle('goreli_zaman', m.group(0), 'haber geç okunabilir; tarihi açık yaz', 'supheli', alan)
            for m in _SAAT_RE.finditer(takimsiz):
                if m.group(0).replace('.', ':').zfill(5) not in o.saatler and ':' in m.group(0) or (
                        '.' in m.group(0) and m.group(0).replace('.', ':').zfill(5) not in o.saatler
                        and o.saatler):
                    ekle('saat', m.group(0), f'notta saat {", ".join(o.saatler) or "yok"}', alan=alan)

            # Seri / form
            gecen = _gecen_takimlar(cumle, o.form.keys())
            for m in _SERI_RE.finditer(k):
                n = _sayi(m.group(1)) or 0
                sonuc = 'G' if m.group(2) in ('galibiyet', 'zafer', 'kazan') else 'M'
                if not o.form:
                    ekle('seri', m.group(0), 'notta form verisi yok', alan=alan)
                elif len(gecen) == 1 and n > _seri_uzunlugu(o.form[gecen[0]], sonuc):
                    ekle('seri', m.group(0), f'{gecen[0]} için gerçek seri '
                         f'{_seri_uzunlugu(o.form[gecen[0]], sonuc)}', alan=alan)
                elif len(gecen) != 1 and all(n > _seri_uzunlugu(f, sonuc) for f in o.form.values()):
                    ekle('seri', m.group(0), 'hiçbir takımın böyle bir serisi yok', alan=alan)
            for m in _SON_N_RE.finditer(k):
                n, w = _sayi(m.group(1)), _sayi(m.group(2))
                sonuc = 'G' if m.group(3) in ('galibiyet', 'zafer') else 'M'
                adaylar = [o.form[t] for t in gecen] or list(o.form.values())
                if not any(len(f) >= (n or 0) and f[:n].count(sonuc) == w for f in adaylar):
                    ekle('seri', m.group(0), 'form dizisiyle uyuşmuyor', alan=alan)

            # Sürpriz
            if _SURPRIZ_RE.search(k) and not o.surpriz:
                ekle('surpriz', _SURPRIZ_RE.search(k).group(0),
                     'notta SÜRPRİZ yok (favori %65 altı ya da favori kazandı)', alan=alan)

            # Elenme / tur atlama
            if _ELENME_RE.search(k):
                if o.tur != 'turnuva':
                    ekle('elenme', _ELENME_RE.search(k).group(0),
                         'notta turnuva durumu yok; tek maçtan elenme/tur çıkarılamaz', alan=alan)
                elif not (o.gercek_final and re.search(r'final', k)):
                    ekle('elenme', _ELENME_RE.search(k).group(0),
                         'notta kimin elendiği yok (yalnız şampiyon/finalist ve puan tablosu)', 'supheli', alan)

            # Şampiyonluk
            if _SAMPIYON_RE.search(k):
                if o.tur == 'turnuva' and not o.gercek_final:
                    ekle('sampiyon', _SAMPIYON_RE.search(k).group(0), 'grup/lig aşaması: lider, şampiyon değil', alan=alan)
                elif o.tur == 'turnuva' and o.sampiyon:
                    t = _gecen_takimlar(cumle, o.takimlar)
                    if t and o.sampiyon not in t:
                        ekle('sampiyon', _SAMPIYON_RE.search(k).group(0), f'şampiyon {o.sampiyon}', alan=alan)
                elif o.tur in ('ozet', 'onizleme', 'transfer'):
                    ag = 'supheli' if 'final' in _kucuk(o.turnuva) else 'kesin'
                    ekle('sampiyon', _SAMPIYON_RE.search(k).group(0), 'maç notunda şampiyonluk bilgisi yok', ag, alan)

            # Favori
            if _FAVORI_RE.search(k) and o.tur in ('ozet', 'onizleme'):
                if o.tahmin_yok or not o.tahmin:
                    ekle('favori', 'favori', 'notta Fextopus tahmini yok', alan=alan)
                elif o.favori:
                    t = _gecen_takimlar(cumle, o.takimlar)
                    if len(t) == 1 and t[0] != o.favori and not _FAVORI_KARSI_RE.search(k):
                        ekle('favori', 'favori', f'Fextopus favorisi {o.favori}', 'supheli', alan)

            # Önizlemede sonuç
            if o.tur == 'onizleme' and _KAZANDI_RE.search(k) and len(_gecen_takimlar(cumle, o.takimlar)) >= 2 \
                    and not re.search(r'\bson\b|önceki|geçen|daha önce', k):
                ekle('onizleme_sonuc', _KAZANDI_RE.search(k).group(0), 'maç oynanmadı; sonuç yazılamaz', 'supheli', alan)

            # Transfer nedeni
            if o.tur == 'transfer' and o.neden_bilinmiyor and _TRANSFER_NEDEN_RE.search(k):
                ekle('transfer_neden', _TRANSFER_NEDEN_RE.search(k).group(0), 'ayrılık nedeni/bedeli bilinmiyor', alan=alan)

            # Oyun adı
            if _OYUN_ESKI_RE.search(cumle):
                ekle('oyun', _OYUN_ESKI_RE.search(cumle).group(0), f'oyun adı {o.oyun or "CS2"}', alan=alan)

            # Notta olmayan takım
            for t in _gecen_takimlar(cumle, yabanci_takimlar):
                ekle('takim', t, 'bu takım notta yok (uydurma rakip/bağlam)', alan=alan)

    # Aynı ifade aynı alanda bir kez
    tekil, gorulen = [], set()
    for b in bulgular:
        anahtar = (b.tur, b.ifade, b.alan)
        if anahtar not in gorulen:
            gorulen.add(anahtar)
            tekil.append(b)
    return tekil


def kesin_var(bulgular: list[Bulgu]) -> bool:
    return any(b.agirlik == 'kesin' for b in bulgular)


def rapor_metni(bulgular: list[Bulgu]) -> str:
    """_uret_makale'nin yeniden yazdırma istemine eklenecek düzeltme notu."""
    if not bulgular:
        return ''
    satirlar = ['Şu ifadeler rapordaki verilerle çelişiyor ya da raporda yok; düzelt ya da çıkar:']
    gorulen = set()
    for b in bulgular:
        if b.agirlik == 'kesin' and (b.ifade, b.neden) not in gorulen:
            gorulen.add((b.ifade, b.neden))
            satirlar.append(f'- "{b.ifade}": {b.neden}')
    return '\n'.join(satirlar)


_NOT_BASLIKLARI = ('MAÇ ÖZET RAPORU', 'MAÇ ÖNİZLEME RAPORU', 'TURNUVA SONUÇ RAPORU', 'TRANSFER RAPORU')


def bilgi_notu_bul(istem: str) -> str:
    """LLM istemindeki bilgi notunu (rapor başlığından sonuna) ayırır; yoksa ''."""
    s = str(istem or '')
    yerler = [s.find(b) for b in _NOT_BASLIKLARI if s.find(b) != -1]
    return s[min(yerler):] if yerler else ''


def cumle_ayikla(makale: dict, bulgular: list[Bulgu]) -> tuple[dict, int]:
    """Kesin bulgu içeren cümleleri özet ve gövdeden çıkarır (başlığa dokunmaz).
    Boş kalan paragraf düşer. (yeni makale, atılan cümle sayısı) döner."""
    kesin = [b for b in bulgular if b.agirlik == 'kesin']
    if not kesin:
        return makale, 0
    atilan = 0

    def temizle(metin: str) -> str:
        nonlocal atilan
        kalan = []
        for c in _cumleler(metin):
            if any(b.ifade and b.ifade in c for b in kesin):
                atilan += 1
            else:
                kalan.append(c)
        return ' '.join(kalan)

    yeni = dict(makale)
    yeni['summary'] = temizle(makale.get('summary') or '')
    yeni['paragraphs'] = [p for p in (temizle(p) for p in makale.get('paragraphs') or []) if p.strip()]
    return yeni, atilan
