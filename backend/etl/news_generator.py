"""
LLM-powered news article generator.

Pipeline:
  1. Query Supabase for finished matches without a news_articles entry.
  2. Build a compact Fact Sheet per match (token-optimised, no raw JSON).
  3. Send fact sheet to the LLM adapter with the editor system prompt.
  4. Parse the JSON response and persist to news_articles.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from database import Database
from etl.adapters.llm_adapter import BaseLLMAdapter
from etl.dogrulama import bilgi_notu_bul, bilgi_notunu_ayristir, cumle_ayikla, denetle, rapor_metni


class NewsArticleSchema(BaseModel):
    title: str
    summary: str
    paragraphs: list[str]

logger = logging.getLogger(__name__)

# Transfer haberi TTL'i (Gemini #53, 2026-08-28): bundan eski transferlerden haber
# üretilmez. Sebep: news_articles'ta ayrı yayın tarihi alanı yok; eski bir transferden
# bugün üretilen haber "bugünün haberi" gibi görünür ve platformun güncellik algısını
# bozar. Kayıtlar roster_changes'te korunur, yalnızca haber kuyruğuna girmezler.
TRANSFER_NEWS_TTL_DAYS = 14

# Sürpriz = Fextopus favoriye en az bu olasılığı verdi ve favori kaybetti. Tek kaynak:
# haftalık içerik de buradan okur. Eskiden maç haberinde eşik yoktu, %53'lük ıska bile
# "SÜRPRİZ SONUÇ" oluyordu (UX denetimi, 3 Kasım).
SURPRIZ_ESIK = 0.65

# Olgu denetimi (etl/dogrulama.py): haberdeki skor/oran/tarih/iddia bilgi notuyla
# çelişiyor mu. "golge": yalnız loglar, davranış değişmez (ölçüm dönemi). "uygula":
# çelişki varsa bir kez yeniden yazdırır, yine varsa o cümleleri çıkarır.
DOGRULAMA_MODU = os.environ.get("DOGRULAMA_MODU", "golge")

# Turnuvanın asıl finali: "Grand final" ya da yalnız "Final". Ayak finalleri
# ("Upper bracket final") ve yarı/çeyrek finaller eşleşmez.
_FINAL_RE = re.compile(r"^\s*(grand[\s_-]*finals?|finals?)\b", re.IGNORECASE)


def surpriz_mi(pred_a, pred_b, a_kazandi: bool) -> bool:
    """Favori (olasılığı >= SURPRIZ_ESIK) kaybettiyse True. Tahmin yoksa False."""
    if pred_a is None or pred_b is None:
        return False
    pa, pb = float(pred_a), float(pred_b)
    fav_p, fav_a = (pa, True) if pa >= pb else (pb, False)
    return fav_p >= SURPRIZ_ESIK and fav_a != a_kazandi


# DB slug'ı → okurun bildiği ad ("CS-GO" büyük harfle "CSGO" diye habere giriyordu).
_OYUN_ADI = {'valorant': 'VALORANT', 'cs-go': 'CS2', 'csgo': 'CS2', 'cs2': 'CS2',
             'lol': 'LoL', 'league-of-legends': 'LoL', 'dota-2': 'Dota 2', 'dota2': 'Dota 2'}


def oyun_adi(slug) -> str:
    s = str(slug or '').strip().lower()
    return _OYUN_ADI.get(s, s.upper() or 'ESPOR')


_TSI = timezone(timedelta(hours=3))
_AY = ('Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran', 'Temmuz',
       'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık')


def tr_tarih(deger, saatli: bool = True) -> Optional[str]:
    """Fact sheet tarihi → "11 Aralık 2026, 15:00 (TSİ)". Ham ISO verilince 3.5 Flash-Lite
    onu habere aynen yazıyordu ("2026-12-11 12:00:00+00:00 tarihindeki", 9 Ara).
    Ayrıştırılamazsa None (çağıran satırı atlar)."""
    if not deger:
        return None
    if isinstance(deger, datetime):
        dt = deger
    else:
        try:
            dt = datetime.fromisoformat(str(deger).strip().replace('Z', '+00:00'))
        except ValueError:
            return None
    yalniz_gun = not isinstance(deger, datetime) and len(str(deger).strip()) <= 10
    if dt.tzinfo is not None:
        dt = dt.astimezone(_TSI)
    metin = f"{dt.day} {_AY[dt.month - 1]} {dt.year}"
    if saatli and not yalniz_gun:
        metin += f", {dt:%H:%M} (TSİ)"
    return metin

# ── Editor persona injected as system prompt ──────────────────────────────────
SYSTEM_PROMPT = (
    "Sen profesyonel bir espor editörüsün. Maç verilerinden ÖZGÜN, tarafsız Türkçe "
    "haber bültenleri yazıyorsun.\n\n"
    "ÖZGÜNLÜK (EN ÖNEMLİ KURAL):\n"
    "- Her haber birbirinden farklı olmalı. ASLA kalıp/şablon cümle yapısı kullanma.\n"
    "- Habere EN dikkat çekici gerçekle başla: sürpriz sonuç, tahmin farkı (örn. "
    "'Fextopus %95 favori gösteriyordu'), skor, öne çıkan oyuncu ya da turnuva bağlamı. "
    "Her haberi aynı 'X-Tier ... turnuvasında/çerçevesinde' kalıbıyla AÇMA.\n"
    "- Şu dolgu ifadelerini KULLANMA: 'dengeli tempo', 'dar seri', 'geçit vermeyerek', "
    "'sahnedeydi', 'heyecan dolu mücadele', 'nefes kesen', 'zafere ulaştı', "
    "'büyük bir mücadeleye sahne oldu'.\n"
    "- Veri sınırlıysa KISA yaz (2 kısa paragraf). Boş/klişe cümlelerle DOLDURMA.\n\n"
    "İÇERİK KURALLARI:\n"
    "- 'Fextopus' tahmin motorumuzun adıdır; tahmin/favoriden bahsederken yalnız "
    "'Fextopus' de (örn. 'Fextopus favorisi', 'Fextopus tahmini'). 'Yapay zeka', 'AI', "
    "'model', 'tahmin motoru' YAZMA.\n"
    "- Yalnızca fact sheet'teki verileri kullan; oyuncu/istatistik/skor UYDURMA.\n"
    "- Espor jargonuna hakimsin (ACS, clutch, eco, veto, opening duel) ama yalnızca "
    "fact sheet destekliyorsa kullan.\n"
    "- Başlık (title) en fazla 12 kelime, özet (summary) 2-3 cümle.\n"
    "- Gövde 'paragraphs' dizisi: veri zenginse 3-4 paragraf, sınırlıysa 2 paragraf.\n"
    "- JSON string değerlerinin içinde KESİNLİKLE çift tırnak (\") kullanma; "
    "vurgu için yalnızca tek tırnak (') kullan.\n"
    "- Yanıtı yalnızca aşağıdaki JSON şemasında ver; başka hiçbir şey yazma:\n"
    '{"title": "...", "summary": "...", "paragraphs": ["1. paragraf", "2. paragraf"]}'
)

# ── Önizleme (upcoming) editör persona'sı ─────────────────────────────────────
PREVIEW_SYSTEM_PROMPT = (
    "Sen profesyonel bir espor editörüsün. YAKLAŞAN maç verilerinden ÖZGÜN, merak "
    "uyandıran, tarafsız Türkçe maç ÖNİZLEMESİ yazıyorsun.\n\n"
    "ÖZGÜNLÜK (EN ÖNEMLİ KURAL):\n"
    "- Her önizleme farklı olmalı; kalıp/şablon YASAK.\n"
    "- En ayırt edici gerçekle başla: takımların son maç formu (verildiyse), tahmin "
    "farkı ya da turnuva önemi. Hep aynı kalıpla açma.\n"
    "- Şu dolgu ifadelerini KULLANMA: 'dengeli tempo', 'nefes kesen', 'heyecan dolu', "
    "'büyük bir mücadeleye sahne olacak'.\n"
    "- Veri sınırlıysa KISA yaz (2 paragraf); klişeyle DOLDURMA.\n\n"
    "İÇERİK KURALLARI:\n"
    "- Maç henüz OYNANMADI; sonuç/skor uydurma. Form ve favori analizi yaz.\n"
    "- 'Fextopus' tahmin motorumuzun adıdır; tahmin/favoriden bahsederken yalnız "
    "'Fextopus' de (örn. 'Fextopus favorisi', 'Fextopus tahmini'). 'Yapay zeka', 'AI', "
    "'model', 'tahmin motoru' YAZMA.\n"
    "- Fextopus favorisi verildiyse 'kağıt üstünde favori' tonuyla değin; kesin sonuç verme.\n"
    "- Form verisi (son W/L) verildiyse habere doğal işle; UYDURMA yapma.\n"
    "- Başlık (title) en fazla 12 kelime, özet (summary) 2-3 cümle.\n"
    "- Gövde 2-3 paragraf string'i içeren 'paragraphs' dizisi olsun.\n"
    "- JSON string içinde çift tırnak (\") kullanma; vurgu için tek tırnak (').\n"
    "- Yanıtı yalnızca şu JSON şemasında ver:\n"
    '{"title": "...", "summary": "...", "paragraphs": ["1. paragraf", "2. paragraf"]}'
)

# ── Transfer haberi editör persona'sı ─────────────────────────────────────────
TRANSFER_SYSTEM_PROMPT = (
    "Sen profesyonel bir espor transfer muhabirisin. Gelen roster değişikliği "
    "verisini kullanarak espor jargonuna hakim, net ve tarafsız Türkçe transfer "
    "haberi yazıyorsun.\n\n"
    "Kurallar:\n"
    "- Yalnızca fact sheet'teki veriyi kullan; oyuncu/takım/istatistik UYDURMA.\n"
    "- Oyuncunun performans metriği (KDA/Impact) verildiyse habere doğal şekilde "
    "işle (örn. 'son dönemde X K/D ile öne çıkan oyuncu').\n"
    "- Başlık (title) en fazla 12 kelime, özet (summary) 2-3 cümle.\n"
    "- Gövde 2-4 paragraf string'i içeren 'paragraphs' dizisi olsun.\n"
    "- JSON string içinde çift tırnak (\") kullanma; vurgu için tek tırnak (').\n"
    "- Yanıtı yalnızca şu JSON şemasında ver:\n"
    '{"title": "...", "summary": "...", "paragraphs": ["1. paragraf", "2. paragraf"]}'
)

# ── Turnuva sonuç özeti editör persona'sı ─────────────────────────────────────
TOURNAMENT_SYSTEM_PROMPT = (
    "Sen profesyonel bir espor editörüsün. Biten bir turnuvanın SONUÇ ÖZETİ "
    "(recap) haberini, ÖZGÜN ve tarafsız Türkçe olarak yazıyorsun.\n\n"
    "ÖZGÜNLÜK:\n"
    "- Şampiyonla ve en çarpıcı gerçekle (final skoru, sürpriz, dominant kampanya) başla.\n"
    "- Kalıp/şablon YASAK; klişe dolgu ('nefes kesen', 'unutulmaz') kullanma.\n\n"
    "İÇERİK KURALLARI:\n"
    "- Yalnızca fact sheet'teki veriyi kullan; şampiyon/skor/takım UYDURMA.\n"
    "- 'Aşama tipi'ne SAYGI göster: eleme/final ise 'şampiyon' de; grup/lig aşamasıysa "
    "'şampiyon' DEME, 'grubu/aşamayı lider tamamladı' de.\n"
    "- Lider/şampiyon, rakip ve puan durumuna değin; öne çıkan sonuçları işle.\n"
    "- Başlık (title) en fazla 12 kelime, özet (summary) 2-3 cümle.\n"
    "- Gövde 3-4 paragraf string'i içeren 'paragraphs' dizisi olsun.\n"
    "- JSON string içinde çift tırnak (\") kullanma; vurgu için tek tırnak (').\n"
    "- Yanıtı yalnızca şu JSON şemasında ver:\n"
    '{"title": "...", "summary": "...", "paragraphs": ["1. paragraf", "2. paragraf"]}'
)

# Özel adlar çevrilmez (22 Eyl): Champions önizlemesinin başlığı "VCT Şampiyonlar
# Ligi" çıktı — futboldaki turnuvanın adı. Dört persona da aynı kuralı alır.
_AD_KURALI = (
    "\n\nÖZEL ADLAR: Turnuva, lig ve takım adlarını ÇEVİRME; rapordaki yazımıyla kullan. "
    "Örn. 'VCT Champions' ASLA 'Şampiyonlar Ligi' olmaz, 'Masters' 'Ustalar' olmaz."
    # Oyun adı (4 Kas UX P3): oyun_adi() öncesi üretilen haberlerde 'CSGO karşılaşması' vardı;
    # LLM rapor 'CS2' dese de kendi bilgisinden eski adı yazabilir.
    "\n\nOYUN ADI: Oyunu yalnız rapordaki 'Oyun:' satırının yazımıyla an (CS2, VALORANT, LoL). "
    "'CSGO', 'CS:GO', 'CS-GO' ASLA yazma; oyun Counter-Strike 2'dir."
    # Yazım (18 Kas haftalık denetim): 22 başlıkta "Playoffları'nda", 96'sında "Playoff'larında";
    # "United21 Season 58" başlıkta "Sezon 58" oldu. Üretim sonrası yazim_duzelt() de düzeltir.
    "\n\nKESME İŞARETİ: Yalnız özel adın ekini ayırır (Gen.G'yi, T1'i, Worlds 2026'da). "
    "'playoff' ortak addır, eki kesmeyle ayrılmaz: 'playofflarında', 'playoffa' yaz; "
    "'Playoffları'nda' ve 'Playoff'larında' YANLIŞ. Rapordaki 'Season 58' gibi ifadeler adın "
    "parçasıdır, 'Sezon 58' diye çevirme."
)
# Dolgu ve kaynaksız çıkarım (5 Kas kullanıcı raporu): 30 günde 231 haberin 35'inde
# "yapay zeka tahmin motoru", önizlemelerde "merak konusu", "potansiyel", "moral
# depolaması", turnuva özetinde "her maçın potansiyel bir beklenmedik duruma gebe olduğunu
# gözler önüne serdi". Bilgi taşımaz, toplu üretilmiş metin gibi okunur. Üretim sonrası
# kontrol: dolgu_bul() + NewsGenerator._uret_makale().
_DOLGU_KURALI = (
    "\n\nDOLGU YOK: Her cümle rapordaki bir olguyu (skor, sıra, oran, form, kayıt) söylesin. "
    "Raporda olmayan duygu, beklenti ya da çıkarım YAZMA: moral, motivasyon, özgüven, "
    "momentum, umut, kader, izleyici/taraftar tepkisi; 'merak konusu', 'gözler önüne serdi', "
    "'gözler ... çevrildi', 'potansiyel', '... bekleniyor', '... olabilir', 'dönüm noktası', "
    "'her maçın önemi büyük', 'unutmamak gerekir', 'kıyasıya', 'diken üstünde', 'gebe'. "
    "Söyleyecek olgu bitince yazmayı bırak; kısa haber, dolgulu haberden iyidir."
)
_AD_KURALI_TUM = _AD_KURALI + _DOLGU_KURALI
SYSTEM_PROMPT += _AD_KURALI_TUM
PREVIEW_SYSTEM_PROMPT += _AD_KURALI_TUM
TRANSFER_SYSTEM_PROMPT += _AD_KURALI_TUM
TOURNAMENT_SYSTEM_PROMPT += _AD_KURALI_TUM

# Üretim sonrası dolgu kontrolü. İstemdeki listeden dar: yalnız neredeyse her zaman dolgu
# olan kalıplar (yanlış alarm cümle sildirir). Metin Türkçe küçük harfe çevrilip aranır.
_DOLGU_KALIPLARI = [
    (re.compile(p), ad) for p, ad in (
        (r"yapay zek", "yapay zeka"),
        (r"\bmodel(?:imiz|in|i|e|de|den)?\b", "model"),
        (r"tahmin motoru", "tahmin motoru"),
        (r"\bgebe\b", "gebe"),
        (r"potansiyel", "potansiyel"),
        (r"merak (?:konusu|ediliyor|uyandır)|merakla", "merak konusu"),
        (r"gözler önüne", "gözler önüne serdi"),
        (r"gözler(?:i|in)?\s+(?:\S+\s+){0,4}?çevril", "gözler çevrildi"),
        (r"izleyici", "izleyici"),
        (r"taraftar", "taraftar"),
        (r"\bmoral", "moral"),
        (r"özgüven", "özgüven"),
        (r"motivasyon", "motivasyon"),
        (r"momentum", "momentum"),
        (r"umutlar", "umut"),
        (r"\bkader", "kader"),
        (r"bekleniyor", "bekleniyor"),
        (r"\bolabilir\b", "olabilir"),
        (r"dönüm noktası", "dönüm noktası"),
        (r"her maçın", "her maçın"),
        (r"unutmamak gerek", "unutmamak gerekir"),
        (r"kıyasıya", "kıyasıya"),
        (r"diken üstünde", "diken üstünde"),
        (r"nefes kesen|heyecan dolu", "heyecan dolu"),
    )
]
_AI_RE = re.compile(r"\bAI\b")
_CUMLE_RE = re.compile(r"(?<=[.!?])\s+")


def _tr_kucuk(metin) -> str:
    return str(metin or "").replace("İ", "i").replace("I", "ı").lower()


def dolgu_bul(metin, haric: frozenset = frozenset()) -> list[str]:
    """Metindeki dolgu kalıplarının adları. `haric`: raporun kendisinde geçenler (takım/
    turnuva adı kalıba denk gelirse cümle silinmesin)."""
    s = _tr_kucuk(metin)
    bulunan = [ad for rx, ad in _DOLGU_KALIPLARI if ad not in haric and rx.search(s)]
    if "AI" not in haric and _AI_RE.search(str(metin or "")):
        bulunan.append("AI")
    return bulunan


# Üretim sonrası yazım düzeltmesi (istem kuralına uyulmasa da kayda doğru biçim girer).
# "playoff" ortak ad: eki kesmeyle ayrılmaz (TDK) → "Playofflarında". Hem
# "Playoff'larında" hem ekin ortasına kesme koyan "Playoffları'nda" yakalanır. İngilizce
# çoğul "Playoffs" (aşama adı: "Playoffs'ta") eşleşmez: kesmeden önce yalnız Türkçe çoğul eki.
# "Play-In'de" bilerek dışarıda: aşama adı olarak özel ad sayılır, "Play-Inde" okunmaz.
_PLAYOFF_KESME_RE = re.compile(r"\b(play-?off)(l[ae]r[ıi]?)?['’]([a-zçğıöşü]+)", re.IGNORECASE)
_SEZON_RE = re.compile(r"\b[Ss]ezon (\d+)\b")


# Yarım başlık (2 Aralık 2026): LLM başlığı edat/bağlaçta bırakabiliyor ("…MOUZ Karşısında
# Fextopus Tahminine Rağmen"). Kod başlığı kesmiyor; son kelime devam isteyen bir sözcükse
# ya da başlık noktalamayla bitiyorsa _uret_makale bir kez yeniden yazdırır. "…X Karşısında"
# / "…X'e Karşı" bilerek yok: fiilsiz manşet kalıbı, 1.800 haberde ~30 kez geçiyor.
_YARIM_SON_KELIMELER = frozenset({
    "rağmen", "ile", "ve", "veya", "ya", "ama", "fakat", "ancak",
    "için", "gibi", "göre", "kadar", "sonra", "önce", "dolayı", "üzere", "ki", "da", "de",
})


def yarim_baslik(baslik: str) -> bool:
    s = str(baslik or "").strip()
    if not s:
        return False
    if s[-1] in ",:;-–—(":
        return True
    son = s.split()[-1].strip("\"'’”").replace("I", "ı").replace("İ", "i").lower()
    return son in _YARIM_SON_KELIMELER


def yazim_duzelt(article: dict, rapor: str = "") -> dict:
    """Başlık/özet/gövdede playoff kesmesini kaldırır; raporda 'Season N' geçiyorsa
    LLM'in çevirdiği 'Sezon N'yi geri alır (özel adın parçası)."""
    rapor_kucuk = str(rapor or "").lower()

    def duz(s):
        if not isinstance(s, str):
            return s
        s = _PLAYOFF_KESME_RE.sub(lambda m: m.group(1) + (m.group(2) or "") + m.group(3), s)
        return _SEZON_RE.sub(
            lambda m: f"Season {m.group(1)}" if f"season {m.group(1)}" in rapor_kucuk else m.group(0), s)

    for k in ("title", "summary", "content"):
        if k in article:
            article[k] = duz(article[k])
    if isinstance(article.get("paragraphs"), list):
        article["paragraphs"] = [duz(p) for p in article["paragraphs"]]
    return article


def _makale_parcalari(article: dict) -> list[str]:
    paragraflar = article.get("paragraphs")
    if not isinstance(paragraflar, list):
        paragraflar = [article.get("content", "")]
    return [article.get("title", ""), article.get("summary", ""), *paragraflar]


def makale_dolgusu(article: dict, haric: frozenset = frozenset()) -> list[str]:
    return sorted({ad for p in _makale_parcalari(article) for ad in dolgu_bul(p, haric)})


def dolgu_ayikla(article: dict, haric: frozenset = frozenset()) -> tuple[dict, int]:
    """Özet ve paragraflardan dolgu içeren cümleleri çıkarır (başlık kalır). Bir bölüm
    tümüyle boşalacaksa o bölüm olduğu gibi bırakılır. Döner: (yeni makale, atılan cümle)."""
    def temizle(metin: str) -> tuple[str, int]:
        """(temiz metin — tümü dolguysa boş, atılan cümle sayısı)"""
        cumleler = [c for c in _CUMLE_RE.split(str(metin or "").strip()) if c]
        kalan = [c for c in cumleler if not dolgu_bul(c, haric)]
        return " ".join(kalan), len(cumleler) - len(kalan)

    yeni = dict(article)
    atilan = 0
    ozet, n = temizle(article.get("summary", ""))
    if ozet:
        yeni["summary"], atilan = ozet, n
    paragraflar = article.get("paragraphs")
    if isinstance(paragraflar, list):
        sonuc = [temizle(p) for p in paragraflar]
        temiz = [p for p, _ in sonuc if p]
        if temiz:
            yeni["paragraphs"] = temiz
            atilan += sum(n for _, n in sonuc)
    return yeni, atilan

# Türk takımı başlıkta başa: okur takımı adıyla arar ("BBL Esports'ta ..." kalıbı).
# Satırı FactSheetBuilder yalnız turk_takimlar'daki takım için yazar.
_TURK_BASLIK_KURALI = (
    "\n\nTÜRK TAKIMI: Raporda 'Türk takımı:' satırı varsa başlık (title) O TAKIMIN ADIYLA "
    "başlasın, rapordaki yazımıyla ve Türkçe ekiyle (örn. 'BBL Esports, ...', "
    "'Eternal Fire'dan ...', 'FUT Esports'ta ...'). İki Türk takımı varsa biriyle başla. "
    "Bu kural yalnız başlık içindir; gövde yine en dikkat çekici gerçekle açılır."
)
SYSTEM_PROMPT += _TURK_BASLIK_KURALI
PREVIEW_SYSTEM_PROMPT += _TURK_BASLIK_KURALI
TRANSFER_SYSTEM_PROMPT += _TURK_BASLIK_KURALI

# Takım başta olunca kaybeden Türk takımının başlığı fiil arar ve LLM "elendi/veda etti"
# uydurdu (29 Eki denemesi: PGL Bucharest, raporda turnuva durumu yok). Rapor tek maçtır.
SYSTEM_PROMPT += (
    "\n\nTURNUVA DURUMU: Raporda turnuvadaki durum (eleme, tur, sıralama) YOK. 'Elendi', "
    "'veda etti', 'tur atladı', 'finale yükseldi', 'şampiyon oldu', 'yoluna devam etti' gibi "
    "ifadeleri KULLANMA. Kaybeden takım başlıktaysa skoru söyle (örn. 'X, Y'ye 0-2 kaybetti')."
    "\n\nSKOR SIRASI: Raporda skor galip-mağlup sırasıyla verilir. Cümlenin öznesi galipse büyük "
    "sayı önce ('X, Y'yi 2-1 yendi'), kaybedense küçük sayı önce ('Y, X'e 1-2 kaybetti'). "
    "'2:3'lük skorla geride bıraktı' gibi özneyle çelişen sıra YAZMA."
)
# Kadro farkı resmi duyuru değildir (29 Eki denemesi: "resmi açıklamayla ... duyurdu" yazdı).
TRANSFER_SYSTEM_PROMPT += (
    "\n\nKAYNAK: Bilgi takımın güncel kadro listesindeki değişiklikten gelir, resmi bir "
    "açıklamadan DEĞİL. 'Açıkladı', 'duyurdu', 'resmi açıklama', 'imzaladı' YAZMA; "
    "'kadrosunda artık yer almıyor', 'kadrosuna katıldı', 'yollarını ayırdı' gibi yaz."
    # Kaynaksız yorum (4 Kas UX P3): "stratejik bir adım olarak değerlendiriliyor" — kim
    # değerlendiriyor? Raporda değerlendirme yok; haber yalnız olguyu söyler.
    "\n\nYORUM YOK: Raporda olmayan değerlendirme, gerekçe ya da beklenti YAZMA. "
    "'Stratejik bir adım olarak değerlendiriliyor', 'takımı güçlendirmesi bekleniyor', "
    "'yeni bir dönemin başlangıcı', 'kulislere göre', 'uzmanlara göre' gibi kaynağı belirsiz "
    "edilgen yorumlar YASAK. Transferin nedenini ve etkisini bilmiyoruz; yalnız olguyu, "
    "rolü ve (verildiyse) oyuncunun son dönem performansını yaz."
)


def _turk_satiri(*takimlar) -> Optional[str]:
    """(ad, türk_mü) çiftlerinden fact sheet satırı; Türk takımı yoksa None."""
    adlar = [ad for ad, tr in takimlar if tr and ad]
    return f"Türk takımı: {' ve '.join(adlar)}" if adlar else None

# ── Tier display labels ───────────────────────────────────────────────────────
# ⚠️ Etiketlere "Major"/"Premier" gibi ÖZEL AD yazma: LLM bunu turnuvanın adı sanıyor.
# 15 Eyl'de VCT Americas Stage 2 önizlemeleri "VALORANT Major Playoff'ları" diye
# yazılmıştı; kaynağı buradaki "A-Tier (Major)" etiketiydi.
_TIER_LABELS = {
    "S": "S-Tier (en üst seviye)",
    "A": "A-Tier (üst seviye)",
    "B": "B-Tier",
    "C": "C-Tier",
}


def tam_turnuva_adi(lig: Optional[str], etkinlik: Optional[str], sahne: Optional[str]) -> str:
    """PandaScore adı parçalı verir: lig (VCT) + etkinlik (Champions 2026) + sahne (Group C).

    tournaments.name YALNIZ sahnedir. 15 Eyl ölçümü: son 30 günün 657 haberinin
    337'sinde turnuva adı "Playoffs"/"Group Alpha" gibi tek başına anlamsız bir sahneydi
    ve LLM boşluğu uyduruyordu. Site middleware'indeki turnuvaAdi() ile aynı kural:
    etkinlik ligle başlıyorsa lig tekrar edilmez, sahne zaten adın içindeyse eklenmez.
    """
    lig, etkinlik, sahne = (str(x or "").strip() for x in (lig, etkinlik, sahne))
    tam = etkinlik
    if lig and etkinlik and not etkinlik.lower().startswith(lig.lower()):
        tam = f"{lig} {etkinlik}"
    elif lig and not etkinlik:
        tam = lig
    if not tam:
        return sahne
    if not sahne or sahne.lower() in tam.lower():
        return tam
    return f"{tam} · {sahne}"


class FactSheetBuilder:
    """
    Extracts structured match context for LLM input.

    Deliberately excludes raw PandaScore JSON blobs to keep token count low
    (target: ~200-350 tokens per fact sheet).
    """

    @staticmethod
    def _fmt_seconds(seconds: Optional[float]) -> Optional[str]:
        if not seconds:
            return None
        return f"{int(seconds // 60)} dk"

    @staticmethod
    def _fmt_form(name: str, form: Optional[dict]) -> Optional[str]:
        """Takım form dict'ini tek satır metne çevirir. Veri yoksa None."""
        if not form or not form.get("n"):
            return None
        # ⚠️ SIRA AÇIKÇA YAZILIR (22 Eyl). Eskiden "(LLWWW)" gibi çıplak dizi
        # veriliyordu; LLM ters okudu ve son iki maçını KAYBEDEN NRG için "art arda
        # gelen son iki galibiyet" yazdı (VCT Champions önizlemesi, yayında).
        ad = {"W": "galibiyet", "L": "mağlubiyet", "D": "berabere/sonuçsuz"}
        sira = ", ".join(ad[r] for r in form["form"])
        son = ad[form["form"][0]]
        skor = f"{form['wins']}G-{form['losses']}M" + (f"-{form['draws']}B" if form.get("draws") else "")
        return (f"{name} son {form['n']} maç {skor}. En YENİDEN en ESKİYE: {sira}. "
                f"En son maçı: {son}.")

    @staticmethod
    def _fmt_record(a_name: str, rec_a: Optional[dict], b_name: str, rec_b: Optional[dict]) -> Optional[str]:
        """Turnuva içi W-L kayıtlarını tek satıra döker (turnuva sıralaması bağlamı)."""
        parts = []
        for name, rec in ((a_name, rec_a), (b_name, rec_b)):
            if rec and (rec.get("w") or rec.get("l")):
                parts.append(f"{name} {rec['w']}G-{rec['l']}M")
        return " | ".join(parts) if parts else None

    @staticmethod
    def build_preview(match: dict, form_a: Optional[dict] = None, form_b: Optional[dict] = None,
                      rec_a: Optional[dict] = None, rec_b: Optional[dict] = None) -> str:
        """
        Yaklaşan (upcoming) maç için önizleme fact sheet'i — final skor yok;
        tahmin, tier, takım, zaman, son maç formu ve turnuva içi kayıt kullanılır.
        """
        team_a = match.get("team_a") or {}
        team_b = match.get("team_b") or {}
        tournament = match.get("tournament") or {}
        a_name = team_a.get("name") or "Team A"
        b_name = team_b.get("name") or "Team B"

        tier = str(tournament.get("tier") or match.get("tier") or "C").upper()
        tier_label = _TIER_LABELS.get(tier, "Bilinmeyen Tier")
        t_name = tournament.get("name") or match.get("tournament_name") or "Ana Sahne"
        game = oyun_adi((match.get("game") or {}).get("slug") or match.get("game_slug"))
        when = tr_tarih(match.get("scheduled_at")) or "yakında"

        lines = [
            "MAÇ ÖNİZLEME RAPORU",
            f"Turnuva: {t_name} [{tier_label}]",
            f"Oyun: {game}",
            f"Eşleşme: {a_name} vs {b_name}",
            f"Tarih: {when}",
        ]
        turk = _turk_satiri((a_name, match.get("tr_a")), (b_name, match.get("tr_b")))
        if turk:
            lines.append(turk)
        # Hibrit veri derinliği: son maç formu (varsa)
        for line in (FactSheetBuilder._fmt_form(a_name, form_a), FactSheetBuilder._fmt_form(b_name, form_b)):
            if line:
                lines.append(f"Form: {line}")
        rec_line = FactSheetBuilder._fmt_record(a_name, rec_a, b_name, rec_b)
        if rec_line:
            lines.append(f"Turnuva içi kayıt: {rec_line}")

        pred_a = match.get("prediction_team_a")
        pred_b = match.get("prediction_team_b")
        if pred_a is not None and pred_b is not None:
            # Yüzdeyle ver: ondalık (0.62) "yüzde 0.62'lik oran" diye habere giriyordu (6 Kas)
            pa, pb = round(float(pred_a) * 100), round(float(pred_b) * 100)
            if pa == pb:
                lines.append(f"Fextopus tahmini: {a_name} %{pa}, {b_name} %{pb} (başa baş; favori yok)")
            else:
                fav = a_name if pa > pb else b_name
                lines.append(f"Fextopus favorisi: {fav} (tahmin {a_name} %{pa}, {b_name} %{pb})")
        else:
            # predict.py S/A maçında geçmişi az takıma tahmin yazmaz (2 Ara): önceden
            # 50/50 "başa baş" iki takımı eşit gösteriyordu, "dengeli beklenti" de öyle.
            verisiz = {str(t) for t in (match.get("tahmin_verisiz_takimlar") or [])}
            adlar = [ad for ad, tid in ((a_name, match.get("team_a_id")), (b_name, match.get("team_b_id")))
                     if str(tid) in verisiz]
            if adlar:
                lines.append(f"Fextopus tahmini: yok, {' ve '.join(adlar)} için yeterli maç geçmişi yok "
                             "(favori ya da güç farkı yazma)")
            else:
                lines.append("Fextopus tahmini: henüz yok (favori ya da güç farkı yazma)")
        return "\n".join(lines)

    @staticmethod
    def build_transfer(transfer: dict, player_form: Optional[str] = None) -> str:
        """
        Roster değişikliği için transfer haberi fact sheet'i.
        transfer: {player, old_team, new_team, role, transfer_date, transfer_type, game}
        player_form: opsiyonel performans özeti (KDA/Impact) — varsa derinlik katar.
        """
        player = transfer.get("player") or "Bilinmeyen Oyuncu"
        old_team = transfer.get("old_team")
        new_team = transfer.get("new_team")
        role = transfer.get("role")
        ttype = (transfer.get("transfer_type") or "permanent").lower()
        game = oyun_adi(transfer.get("game"))

        # Kaynak yalnız kadro listesi: katılanın önceki takımı ve ayrılanın yeni takımı ya da
        # ayrılık nedeni (serbest bırakma, yedeğe alma, emeklilik) bilinmez → LLM'e açıkça yaz.
        if new_team and not old_team:
            hareket = (f"{new_team} kadrosuna KATILDI. Önceki takımı kayıtlı değil; "
                       f"önceki takım ya da transfer bedeli UYDURMA")
        elif old_team and not new_team:
            hareket = (f"{old_team} güncel kadrosunda artık YOK (kadrodan ayrıldı). Yeni takımı "
                       f"ve ayrılık nedeni BİLİNMİYOR; serbest bırakıldı, yedeğe alındı, "
                       f"emekli oldu gibi neden UYDURMA")
        else:
            hareket = f"{old_team} → {new_team} TRANSFER oldu"

        lines = [
            "TRANSFER RAPORU",
            f"Oyuncu: {player}",
            f"Oyun: {game}",
            f"Hareket: {hareket}",
        ]
        tarih = tr_tarih(transfer.get("transfer_date"), saatli=False)
        if tarih:
            lines.append(f"Tarih: {tarih}")
        turk = _turk_satiri((new_team, transfer.get("tr_yeni")), (old_team, transfer.get("tr_eski")))
        if turk:
            lines.append(turk)
        if role:
            lines.append(f"Rol: {role}")
        # 'release' yazılmaz: kadro farkından gelen ayrılış da 'release' ve LLM onu
        # "serbest bırakıldı" diye okur; Hareket satırı durumu zaten anlatıyor.
        if ttype in ("loan", "trial"):
            lines.append(f"Transfer tipi: {ttype}")
        if player_form:
            lines.append(f"Oyuncu son dönem performansı: {player_form}")
        return "\n".join(lines)

    @staticmethod
    def build_tournament(tournament: dict, ctx: dict) -> str:
        """
        Biten turnuva için sonuç-özeti fact sheet'i.
        ctx: {champion, runner_up, final_score, standings:[{team,w,l}], total_matches,
              notable:[str], upset_count}
        """
        tier = str(tournament.get("tier") or "C").upper()
        tier_label = _TIER_LABELS.get(tier, "Bilinmeyen Tier")
        t_name = tournament.get("name") or "Turnuva"
        game = oyun_adi(tournament.get("game_slug"))

        # PandaScore turnuvaları AŞAMA'dır (Playoffs/Group Stage). Yalnızca
        # eleme/final aşamasında "şampiyon" gerçekçi; grup aşamasında "lider".
        # ⚠️ Tespit SAHNE adından yapılır, tam addan DEĞİL: "VCT Champions 2026 · Group C"
        # içinde "champion" geçer ve grup aşaması "şampiyon belli oldu" diye yazılırdı.
        name_l = str(tournament.get("stage") or t_name).lower()
        is_final = any(k in name_l for k in (
            "playoff", "final", "knockout", "bracket", "grand", "elimination", "şampiyon", "champion"
        ))
        # Final maçı bulunamadıysa "şampiyon" yazılamaz: puan durumunun lideri yazılır.
        if not ctx.get("final_found"):
            is_final = False

        lines = [
            "TURNUVA SONUÇ RAPORU",
            f"Aşama: {t_name} [{tier_label}]",
            f"Oyun: {game}",
            f"Aşama tipi: {'Eleme/Final (gerçek şampiyon)' if is_final else 'Grup/lig aşaması (lider)'}",
            f"Toplam maç: {ctx.get('total_matches', 0)}",
        ]
        if ctx.get("champion"):
            role = "Şampiyon" if is_final else "Aşama lideri"
            champ_line = f"{role}: {ctx['champion']}"
            if ctx.get("runner_up"):
                champ_line += f" | {'Finalist' if is_final else 'İkinci'}: {ctx['runner_up']}"
            if ctx.get("final_score"):
                champ_line += f" | {'Final' if is_final else 'Son maç'} skoru: {ctx['final_score']}"
            lines.append(champ_line)
        standings = ctx.get("standings") or []
        if standings:
            top = " | ".join(f"{s['team']} ({s['w']}-{s['l']})" for s in standings[:5])
            lines.append(f"Puan durumu (ilk 5, G-M): {top}")
        for note in (ctx.get("notable") or [])[:3]:
            lines.append(f"Öne çıkan sonuç: {note}")
        if ctx.get("upset_count"):
            lines.append(f"Sürpriz sonuç sayısı: {ctx['upset_count']}")
        return "\n".join(lines)

    @staticmethod
    def _dominant_agent(stats: Optional[dict]) -> Optional[str]:
        """player_match_stats.stats jsonb'sindeki maps[].agent'lardan en çok oynananı."""
        maps = (stats or {}).get("maps") if isinstance(stats, dict) else None
        if not isinstance(maps, list):
            return None
        agents = [m.get("agent") for m in maps if isinstance(m, dict) and m.get("agent")]
        if not agents:
            return None
        return Counter(agents).most_common(1)[0][0]

    @staticmethod
    def _format_top_players(player_rows: list[dict]) -> Optional[str]:
        """
        En yüksek KDA'ya sahip oyuncuları tek satırlık öne-çıkanlar metni yapar.
        Hibrit veri derinliği: mevcutsa agent (Valorant) ve HS% de eklenir.
        player_rows: [{nickname, team_name, kills, deaths, assists, hs_percentage, stats}, ...]
        """
        if not player_rows:
            return None
        parts = []
        for p in player_rows[:3]:
            nick = p.get("nickname")
            if not nick:
                continue
            k = int(p.get("kills") or 0)
            d = int(p.get("deaths") or 0)
            a = int(p.get("assists") or 0)
            team = p.get("team_name")
            team_tag = f" ({team})" if team else ""
            agent = FactSheetBuilder._dominant_agent(p.get("stats"))
            agent_tag = f" [{agent}]" if agent else ""
            hs = p.get("hs_percentage")
            hs_tag = f" HS%{int(hs)}" if hs not in (None, 0) else ""
            parts.append(f"{nick}{team_tag}{agent_tag} {k}/{d}/{a}{hs_tag}")
        return " | ".join(parts) if parts else None

    @staticmethod
    def build(match: dict, stats_rows: list[dict], player_rows: Optional[list[dict]] = None,
              rec_a: Optional[dict] = None, rec_b: Optional[dict] = None) -> str:
        team_a = match.get("team_a") or {}
        team_b = match.get("team_b") or {}
        tournament = match.get("tournament") or {}

        a_name = team_a.get("name") or match.get("team_a_name") or "Team A"
        b_name = team_b.get("name") or match.get("team_b_name") or "Team B"
        a_score = int(match.get("team_a_score") or 0)
        b_score = int(match.get("team_b_score") or 0)
        winner_id = str(match.get("winner_id") or "")
        a_id = str(team_a.get("id") or match.get("team_a_id") or "")
        b_id = str(team_b.get("id") or match.get("team_b_id") or "")

        winner_name = a_name if winner_id == a_id else b_name if winner_id == b_id else "Bilinmiyor"
        loser_name = b_name if winner_name == a_name else a_name
        galip_skor, maglup_skor = (b_score, a_score) if winner_id == b_id else (a_score, b_score)
        margin = abs(a_score - b_score)

        # Prediction signals
        pred_a = match.get("prediction_team_a")
        pred_b = match.get("prediction_team_b")
        predicted_winner: Optional[str] = None
        upset = False
        if pred_a is not None and pred_b is not None:
            predicted_winner = a_name if float(pred_a) >= float(pred_b) else b_name
            upset = winner_name != "Bilinmiyor" and surpriz_mi(pred_a, pred_b, winner_name == a_name)
        fav_p = max(float(pred_a), float(pred_b)) if pred_a is not None and pred_b is not None else None

        # Map & tempo signals from match_stats rows
        map_lengths: list[float] = []
        # Oynanan harita = skorların toplamı. games_detail sayılmaz: PandaScore Bo3'te
        # oynanmayan 3. haritayı 'not_started' diye listeliyor → 2-0 biten seriye
        # "üç harita sürdü" yazılıyordu (3.5 Flash-Lite'a geçince sıklaştı, 9 Ara).
        map_count = a_score + b_score

        for row in stats_rows:
            stats = row.get("stats") or {}
            details = stats.get("games_detail") or stats.get("maps") or []
            if isinstance(details, list):
                for detail in details:
                    secs = (
                        detail.get("duration_seconds")
                        or detail.get("duration")
                        or detail.get("round_time")
                        or 0
                    )
                    if isinstance(secs, (int, float)) and secs > 0:
                        map_lengths.append(float(secs))

        avg_secs = sum(map_lengths) / len(map_lengths) if map_lengths else None
        longest_secs = max(map_lengths) if map_lengths else None
        tempo = "dengeli tempo"
        if avg_secs is not None:
            if avg_secs <= 1500:
                tempo = "hızlı tempo"
            elif avg_secs >= 2200:
                tempo = "uzun round temposu"

        tier = str(tournament.get("tier") or match.get("tier") or "C").upper()
        tier_label = _TIER_LABELS.get(tier, "Bilinmeyen Tier")
        t_name = tournament.get("name") or match.get("tournament_name") or "Ana Sahne"
        game = oyun_adi((match.get("game") or {}).get("slug") or match.get("game_slug"))

        lines = [
            "MAÇ ÖZET RAPORU",
            f"Turnuva: {t_name} [{tier_label}]",
            f"Oyun: {game}",
            # Skor galip önce: A-B sırası verilince galip B'de "X, Y'yi 2:3'lük skorla geride
            # bıraktı" yazıyordu (UX denetimi, 3 Kas).
            f"Galip: {winner_name} | Mağlup: {loser_name} | Skor (galip-mağlup): {galip_skor}-{maglup_skor}",
            f"Harita sayısı: {map_count or 1} | Tempo: {tempo}",
        ]
        turk = _turk_satiri((a_name, match.get("tr_a")), (b_name, match.get("tr_b")))
        if turk:
            lines.append(turk)
        if FactSheetBuilder._fmt_seconds(avg_secs):
            lines.append(f"Ort. harita süresi: {FactSheetBuilder._fmt_seconds(avg_secs)}")
        if FactSheetBuilder._fmt_seconds(longest_secs):
            lines.append(f"En uzun harita: {FactSheetBuilder._fmt_seconds(longest_secs)}")
        top_players = FactSheetBuilder._format_top_players(player_rows or [])
        if top_players:
            lines.append(f"Öne çıkan oyuncular (K/D/A): {top_players}")
        rec_line = FactSheetBuilder._fmt_record(a_name, rec_a, b_name, rec_b)
        if rec_line:
            lines.append(f"Turnuva içi kayıt: {rec_line}")
        if pred_a is not None and pred_b is not None:
            lines.append(
                f"Fextopus tahmini: {a_name} %{round(float(pred_a) * 100)}, "
                f"{b_name} %{round(float(pred_b) * 100)}"
            )
        if upset:
            lines.append(
                f"⚠️ SÜRPRİZ: Tahmin edilen galip {predicted_winner} iken {winner_name} kazandı"
            )
        else:
            if predicted_winner and winner_name != "Bilinmiyor" and predicted_winner != winner_name:
                lines.append(
                    f"Not: Fextopus {predicted_winner} için yalnız %{round(fav_p * 100)} vermişti; başa baş "
                    "sayılır, 'sürpriz', 'şok' ya da 'beklenmedik' deme."
                )
            if margin >= 2:
                lines.append(f"Maç tipi: Dominant galibiyet (fark {margin})")
            else:
                lines.append(f"Maç tipi: Dar seri (fark {margin})")

        return "\n".join(lines)


class NewsGenerator:
    """Fetches unprocessed finished matches and writes LLM-generated articles."""

    def __init__(self, llm_adapter: BaseLLMAdapter) -> None:
        self._llm = llm_adapter

    # ── DB helpers ────────────────────────────────────────────────────────────

    def _fetch_unprocessed(self, hours_back: int = 24) -> list[dict]:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours_back)).isoformat()
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        m.id, m.scheduled_at, m.winner_id,
                        m.team_a_id, m.team_b_id,
                        m.team_a_score, m.team_b_score,
                        m.prediction_team_a, m.prediction_team_b,
                        t_a.id       AS ta_id,
                        t_a.name     AS ta_name,
                        t_a.logo_url AS ta_logo,
                        t_b.id       AS tb_id,
                        t_b.name     AS tb_name,
                        t_b.logo_url AS tb_logo,
                        tn.id        AS tn_id,
                        tn.name      AS tn_name,
                        tn.league_name AS tn_league,
                        tn.event_name  AS tn_event,
                        tn.tier      AS tn_tier,
                        g.slug       AS game_slug,
                        f.tr_a, f.tr_b
                    FROM matches m
                    LEFT JOIN teams       t_a ON t_a.id = m.team_a_id
                    LEFT JOIN teams       t_b ON t_b.id = m.team_b_id
                    LEFT JOIN tournaments tn  ON tn.id  = m.tournament_id
                    LEFT JOIN games       g   ON g.id   = m.game_id
                    CROSS JOIN LATERAL (
                        SELECT UPPER(LEFT(COALESCE(tn.tier, ''), 1)) AS sev,
                               COALESCE(m.number_of_games, 1) >= 3   AS bo3,
                               EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = m.team_a_id) AS tr_a,
                               EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = m.team_b_id) AS tr_b,
                               COALESCE((m.prediction_team_a >= %(esik)s AND m.winner_id = m.team_b_id)
                                     OR (m.prediction_team_b >= %(esik)s AND m.winner_id = m.team_a_id),
                                        false) AS surpriz
                    ) f
                    WHERE m.status = 'finished'
                      AND m.scheduled_at >= %(since)s
                      AND NOT EXISTS (
                          SELECT 1 FROM news_articles na
                          WHERE na.match_id = m.id AND na.variant <> 'preview'
                      )
                      -- Kapsam (kurucu kararı, 24 Eki): S/A hepsi + seçili Türk takımı
                      -- maçları; Türk olmayan B/C/D yok. Kural _is_newsworthy ile uyumlu
                      -- tutulur: kapının atlayacağı maç burada seçilirse her koşuda
                      -- yeniden seçilip LIMIT'i tıkar (atlananlar işaretlenmiyor).
                      AND (
                          f.sev IN ('S', 'A')
                          OR ((f.tr_a OR f.tr_b) AND f.sev IN ('B', 'C') AND (f.bo3 OR f.surpriz))
                          OR ((f.tr_a OR f.tr_b) AND f.sev NOT IN ('S', 'A', 'B', 'C')
                              AND ((f.tr_a AND f.tr_b AND f.bo3) OR f.surpriz))
                      )
                    ORDER BY m.scheduled_at DESC
                    LIMIT 20
                    """,
                    {"since": since, "esik": SURPRIZ_ESIK},
                )
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _fetch_stats(self, match_id) -> list[dict]:
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT team_id, stats FROM match_stats WHERE match_id = %s",
                    (match_id,),
                )
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _fetch_player_stats(self, match_id) -> list[dict]:
        """
        Maçın en yüksek kill'e sahip oyuncularını döner (Hibrit Adapter ile
        player_match_stats dolduğunda makaleleri zenginleştirir). Veri yoksa [].

        OPSİYONEL zenginleştirme: şema/veri sorununda [] döner — haber üretimini
        ASLA çökertmez (no silent fail: hata loglanır).
        """
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT p.nickname, t.name AS team_name,
                               pms.kills, pms.deaths, pms.assists,
                               pms.hs_percentage, pms.impact_score, pms.stats
                        FROM player_match_stats pms
                        JOIN players p ON p.id = pms.player_id
                        LEFT JOIN teams t ON t.id = pms.team_id
                        WHERE pms.match_id = %s AND pms.kills IS NOT NULL
                        ORDER BY pms.kills DESC NULLS LAST
                        LIMIT 5
                        """,
                        (match_id,),
                    )
                    cols = [d[0] for d in cur.description]
                    return [dict(zip(cols, row)) for row in cur.fetchall()]
        except Exception as exc:
            logger.warning("⚠️  player_match_stats okunamadı (atlanıyor) match %s: %s", match_id, exc)
            return []

    def _fetch_team_form(self, team_id, limit: int = 5) -> Optional[dict]:
        """
        Takımın son N bitmiş maçının W/L formu (önizleme fact sheet'ini derinleştirir).
        Veri yoksa None döner — önizleme üretimini ASLA çökertmez.
        Dönüş: {"n": int, "wins": int, "losses": int, "form": "WWLWL"}  (yeni→eski)
        """
        if not team_id:
            return None
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT winner_id
                        FROM matches
                        WHERE status = 'finished'
                          AND (team_a_id = %s OR team_b_id = %s)
                        ORDER BY scheduled_at DESC
                        LIMIT %s
                        """,
                        (team_id, team_id, limit),
                    )
                    rows = cur.fetchall()
        except Exception as exc:
            logger.warning("⚠️  takım formu okunamadı (atlanıyor) team %s: %s", team_id, exc)
            return None
        if not rows:
            return None
        tid = str(team_id)
        # Kazananı olmayan bitmiş maç (1-1, sonuçsuz; 271 maç) MAĞLUBİYET DEĞİL, "D".
        # Eskiden L sayılıyordu → Paper Rex'in 1-1'i önizlemede yenilgi olarak yazıldı.
        results = ["D" if w[0] is None else ("W" if str(w[0]) == tid else "L") for w in rows]
        return {
            "n": len(results), "wins": results.count("W"), "losses": results.count("L"),
            "draws": results.count("D"), "form": "".join(results),
        }

    def _fetch_tournament_record(self, tournament_id, team_id) -> Optional[dict]:
        """
        Takımın BU turnuvadaki W-L kaydı (turnuva sıralaması bağlamı). Veri yoksa None.
        Üretimi ASLA çökertmez.
        """
        if not tournament_id or not team_id:
            return None
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            COUNT(*) FILTER (WHERE winner_id = %s) AS wins,
                            COUNT(*) FILTER (WHERE winner_id IS NOT NULL AND winner_id <> %s) AS losses
                        FROM matches
                        WHERE tournament_id = %s AND status = 'finished'
                          AND (team_a_id = %s OR team_b_id = %s) AND winner_id IS NOT NULL
                        """,
                        (team_id, team_id, tournament_id, team_id, team_id),
                    )
                    w, l = cur.fetchone()
        except Exception:
            return None
        w, l = int(w or 0), int(l or 0)
        return {"w": w, "l": l} if (w or l) else None

    @staticmethod
    def _is_newsworthy(match: dict, player_rows: list) -> bool:
        """
        Kalite kapısı: benzersiz içerik üretilebilecek maçlar. Düşük-tier + tek
        harita (Bo1) + oyuncu istatistiği yok + sürpriz değil = kaçınılmaz olarak
        şablon/dolgu haber → ATLA (duplicate content SEO'ya zarar verir).
        Haberlik sinyaller: tier (S/A/B) VEYA oyuncu-stat VEYA çok-harita VEYA upset.
        (Gemini #16b: içerik hacmi için B-tier de dahil; büyük-turnuva filtresi
        _fetch_unprocessed'te değil, kapsam _fetch tarafında yönetiliyor.)
        """
        tier = str((match.get("tournament") or {}).get("tier") or "C").upper()
        if tier in ("S", "A", "B"):
            return True
        if player_rows:
            return True
        a = int(match.get("team_a_score") or 0)
        b = int(match.get("team_b_score") or 0)
        if max(a, b) >= 2:   # çok haritalı seri (Bo3+)
            return True
        pa, pb = match.get("prediction_team_a"), match.get("prediction_team_b")
        if pa is not None and pb is not None:
            wid = str(match.get("winner_id") or "")
            aid = str((match.get("team_a") or {}).get("id") or "")
            bid = str((match.get("team_b") or {}).get("id") or "")
            winner = aid if wid == aid else (bid if wid == bid else "")
            if winner and surpriz_mi(pa, pb, winner == aid):   # sürpriz sonuç
                return True
        return False

    def _denormalize(self, row: dict) -> dict:
        """Map the flat JOIN row into the nested structure FactSheetBuilder expects."""
        return {
            **row,
            "team_a": {"id": row["ta_id"], "name": row["ta_name"], "logo_url": row["ta_logo"]},
            "team_b": {"id": row["tb_id"], "name": row["tb_name"], "logo_url": row["tb_logo"]},
            "tournament": {
                "id": row["tn_id"],
                "name": tam_turnuva_adi(row.get("tn_league"), row.get("tn_event"), row["tn_name"]),
                "stage": row["tn_name"],
                "tier": row["tn_tier"],
            },
            "game": {"slug": row["game_slug"]},
        }

    def _parse_llm_json(self, raw: str) -> Optional[dict]:
        """
        Parse Gemini structured-output JSON.

        Gemini's native response_schema guarantees a valid, schema-conformant
        JSON object — so a single json.loads() call is sufficient.
        The fence-cleanup fallback is kept as a last resort against SDK regressions.
        """
        text = raw.strip()

        try:
            data = json.loads(text, strict=False)
            if isinstance(data, dict) and "title" in data:
                return data
            logger.warning("❌ Beklenmeyen şema. Gelen anahtarlar: %s", list(data.keys()) if isinstance(data, dict) else type(data))
        except json.JSONDecodeError as exc:
            logger.warning("❌ JSON Decode Hatası: %s", exc)

        # Last-resort fence cleanup (should never trigger with response_schema)
        cleaned = text.replace("```json", "").replace("```", "").strip()
        if cleaned != text:
            try:
                data = json.loads(cleaned, strict=False)
                if isinstance(data, dict) and "title" in data:
                    logger.debug("JSON parsed after fence cleanup")
                    return data
            except json.JSONDecodeError:
                pass

        logger.warning("❌ LLM JSON parse tamamen başarısız. Ham metin:\n%s", raw)
        return None

    def _save_article(self, match: dict, article: dict) -> None:
        team_a = match["team_a"]
        team_b = match["team_b"]
        tournament = match["tournament"]
        a_score = int(match.get("team_a_score") or 0)
        b_score = int(match.get("team_b_score") or 0)
        a_name = team_a.get("name") or "Team A"
        b_name = team_b.get("name") or "Team B"

        winner_id = str(match.get("winner_id") or "")
        a_id = str(team_a.get("id") or "")
        b_id = str(team_b.get("id") or "")
        winner_name = a_name if winner_id == a_id else b_name if winner_id == b_id else "?"

        pred_a = match.get("prediction_team_a")
        pred_b = match.get("prediction_team_b")
        upset = False
        if pred_a is not None and pred_b is not None:
            upset = winner_name != "?" and surpriz_mi(pred_a, pred_b, winner_name == a_name)
        margin = abs(a_score - b_score)
        variant = "upset" if upset else ("stomp" if margin >= 2 else "close")

        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO news_articles (
                        match_id, title, summary, content, variant,
                        game_slug, tier, tournament_name, tournament_id,
                        team_a_name, team_b_name, team_a_logo, team_b_logo, hero_score
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (match_id) DO UPDATE SET
                        title = EXCLUDED.title, summary = EXCLUDED.summary,
                        content = EXCLUDED.content, variant = EXCLUDED.variant,
                        hero_score = EXCLUDED.hero_score, created_at = now(),
                        -- Önizleme eski adla ("Group A") yazılmış olabilir (15 Eyl öncesi)
                        tournament_name = EXCLUDED.tournament_name
                    WHERE news_articles.variant = 'preview'
                    """,
                    (
                        match["id"],
                        article.get("title", ""),
                        article.get("summary", ""),
                        "\n\n".join(article["paragraphs"]) if isinstance(article.get("paragraphs"), list) else article.get("content", ""),
                        variant,
                        match.get("game_slug"),
                        str(tournament.get("tier") or "C").upper(),
                        tournament.get("name") or "Ana Sahne",
                        tournament.get("id"),
                        a_name,
                        b_name,
                        team_a.get("logo_url"),
                        team_b.get("logo_url"),
                        f"{a_name} {a_score} - {b_score} {b_name}",
                    ),
                )
            conn.commit()

    # ── Public entry point ────────────────────────────────────────────────────

    def generate_pending(self, hours_back: int = 24) -> dict:
        """
        Find finished matches without an article and generate one for each.

        Returns stats: {attempted, generated, failed}.
        """
        rows = self._fetch_unprocessed(hours_back=hours_back)
        logger.info("📰 Haber üretilecek maç: %d", len(rows))
        stats = {"attempted": len(rows), "generated": 0, "failed": 0, "skipped": 0}

        for row in rows:
            match = self._denormalize(row)
            player_rows = self._fetch_player_stats(match["id"])

            # Kalite kapısı: şablon/dolgu üretecek zayıf maçları atla
            if not self._is_newsworthy(match, player_rows):
                stats["skipped"] += 1
                logger.info("⏭️  Atlandı (haberlik değil) match_id=%s", match["id"])
                continue

            stats_rows = self._fetch_stats(match["id"])
            tn_id = match["tournament"].get("id")
            rec_a = self._fetch_tournament_record(tn_id, match["team_a"].get("id"))
            rec_b = self._fetch_tournament_record(tn_id, match["team_b"].get("id"))
            fact_sheet = FactSheetBuilder.build(match, stats_rows, player_rows, rec_a=rec_a, rec_b=rec_b)
            user_prompt = (
                "Aşağıdaki maç özet raporunu kullanarak Türkçe haber bülteni üret:\n\n"
                + fact_sheet
            )

            article = self._uret_makale(user_prompt, match["id"])
            if article is None:
                stats["failed"] += 1
                continue

            try:
                self._save_article(match, article)
                stats["generated"] += 1
                logger.info(
                    "✅ Haber yazıldı  match_id=%-10s  %s",
                    match["id"],
                    article.get("title", "")[:60],
                )
            except Exception as exc:
                logger.warning("⚠️  DB kayıt hatası match %s: %s", match["id"], exc)
                stats["failed"] += 1

            time.sleep(4)

        return stats

    # ── Önizleme (upcoming) üretimi ───────────────────────────────────────────

    def _fetch_upcoming_for_preview(self, hours_ahead: int = 48) -> list[dict]:
        """
        Önümüzdeki X saatteki, makalesi olmayan upcoming maçlar.
        Kapsam (Gemini #16b): yüksek tier (S/A) VEYA B-tier BÜYÜK turnuva (≥8 maç).
        prize_pool DB'de boş olduğundan "büyük" = turnuva maç sayısı proxy'si.
        """
        until = (datetime.now(timezone.utc) + timedelta(hours=hours_ahead)).isoformat()
        now = datetime.now(timezone.utc).isoformat()
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        m.id, m.scheduled_at,
                        m.team_a_id, m.team_b_id,
                        m.prediction_team_a, m.prediction_team_b, m.tahmin_verisiz_takimlar,
                        t_a.id AS ta_id, t_a.name AS ta_name, t_a.logo_url AS ta_logo,
                        t_b.id AS tb_id, t_b.name AS tb_name, t_b.logo_url AS tb_logo,
                        tn.id AS tn_id, tn.name AS tn_name, tn.tier AS tn_tier,
                        tn.league_name AS tn_league, tn.event_name AS tn_event,
                        g.slug AS game_slug,
                        EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = m.team_a_id) AS tr_a,
                        EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = m.team_b_id) AS tr_b
                    FROM matches m
                    LEFT JOIN teams       t_a ON t_a.id = m.team_a_id
                    LEFT JOIN teams       t_b ON t_b.id = m.team_b_id
                    LEFT JOIN tournaments tn  ON tn.id  = m.tournament_id
                    LEFT JOIN games       g   ON g.id   = m.game_id
                    WHERE m.status IN ('not_started', 'upcoming')
                      AND m.scheduled_at BETWEEN %s AND %s
                      AND (
                          UPPER(COALESCE(tn.tier, 'C')) IN ('S', 'A')
                          OR (
                              UPPER(COALESCE(tn.tier, 'C')) = 'B'
                              AND (SELECT COUNT(*) FROM matches mm WHERE mm.tournament_id = tn.id) >= 8
                          )
                      )
                      AND t_a.name IS NOT NULL AND t_b.name IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM news_articles na WHERE na.match_id = m.id
                      )
                    ORDER BY
                      CASE UPPER(COALESCE(tn.tier, 'C')) WHEN 'S' THEN 0 WHEN 'A' THEN 1 ELSE 2 END,
                      m.scheduled_at ASC
                    LIMIT 12
                    """,
                    (now, until),
                )
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _save_preview(self, match: dict, article: dict) -> None:
        """Önizleme makalesini variant='preview' ile kaydeder (skor yok, conflict'te dokunma)."""
        team_a = match["team_a"]; team_b = match["team_b"]; tournament = match["tournament"]
        a_name = team_a.get("name") or "Team A"
        b_name = team_b.get("name") or "Team B"
        content = "\n\n".join(article["paragraphs"]) if isinstance(article.get("paragraphs"), list) else article.get("content", "")
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO news_articles (
                        match_id, title, summary, content, variant,
                        game_slug, tier, tournament_name, tournament_id,
                        team_a_name, team_b_name, team_a_logo, team_b_logo, hero_score
                    )
                    VALUES (%s, %s, %s, %s, 'preview', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (match_id) DO NOTHING
                    """,
                    (
                        match["id"], article.get("title", ""), article.get("summary", ""), content,
                        match.get("game_slug"), str(tournament.get("tier") or "C").upper(),
                        tournament.get("name") or "Ana Sahne", tournament.get("id"),
                        a_name, b_name, team_a.get("logo_url"), team_b.get("logo_url"),
                        f"{a_name} vs {b_name}",
                    ),
                )
            conn.commit()

    def generate_previews(self, hours_ahead: int = 48) -> dict:
        """Yaklaşan yüksek-tier maçlar için LLM önizleme makaleleri üret."""
        rows = self._fetch_upcoming_for_preview(hours_ahead=hours_ahead)
        logger.info("🔮 Önizleme üretilecek maç: %d", len(rows))
        stats = {"attempted": len(rows), "generated": 0, "failed": 0}

        for row in rows:
            match = self._denormalize(row)
            form_a = self._fetch_team_form(match["team_a"].get("id"))
            form_b = self._fetch_team_form(match["team_b"].get("id"))
            tn_id = match["tournament"].get("id")
            rec_a = self._fetch_tournament_record(tn_id, match["team_a"].get("id"))
            rec_b = self._fetch_tournament_record(tn_id, match["team_b"].get("id"))
            fact_sheet = FactSheetBuilder.build_preview(match, form_a=form_a, form_b=form_b, rec_a=rec_a, rec_b=rec_b)
            user_prompt = (
                "Aşağıdaki yaklaşan maç önizleme raporunu kullanarak Türkçe maç önizlemesi üret:\n\n"
                + fact_sheet
            )

            article = self._uret_makale(user_prompt, match["id"], system_prompt=PREVIEW_SYSTEM_PROMPT)
            if article is None:
                stats["failed"] += 1
                continue
            try:
                self._save_preview(match, article)
                stats["generated"] += 1
                logger.info("✅ Önizleme yazıldı  match_id=%-10s  %s", match["id"], article.get("title", "")[:60])
            except Exception as exc:
                logger.warning("⚠️  Önizleme kayıt hatası match %s: %s", match["id"], exc)
                stats["failed"] += 1
            time.sleep(4)

        return stats

    # ── Transfer haberi üretimi ───────────────────────────────────────────────

    def _fetch_pending_transfers(self, limit: int = 15) -> list[dict]:
        """news_generated=false, oyuncusu DB'de çözülmüş roster değişiklikleri."""
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT rc.id AS rc_id, p.id AS player_id, p.nickname AS player,
                           rc.source_team_id, rc.target_team_id, rc.data_source,
                           COALESCE(st.name, rc.raw_payload->>'old_team') AS old_team,
                           COALESCE(tt.name, rc.raw_payload->>'new_team') AS new_team,
                           st.logo_url AS old_logo, tt.logo_url AS new_logo,
                           rc.raw_payload->>'role' AS role,
                           rc.raw_payload->>'game' AS game,
                           rc.transfer_date, rc.transfer_type,
                           EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = rc.source_team_id) AS tr_eski,
                           EXISTS (SELECT 1 FROM turk_takimlar k WHERE k.team_id = rc.target_team_id) AS tr_yeni
                    FROM roster_changes rc
                    JOIN players p ON p.id = rc.player_id
                    LEFT JOIN teams st ON st.id = rc.source_team_id
                    LEFT JOIN teams tt ON tt.id = rc.target_team_id
                    WHERE rc.news_generated = false
                      AND rc.player_id IS NOT NULL
                      -- Ayrılış (yeni takım yok, sync_players Türk takımı için yazar):
                      -- PandaScore oyuncuyu bir koşu düşürüp geri ekleyebilir → 12 saat
                      -- bekle; oyuncu eski takımına döndüyse ya da sonradan yeni takımı
                      -- belli olduysa (yeni kayıt o haberi taşır) yazma.
                      AND (rc.target_team_id IS NOT NULL OR (
                          rc.created_at < NOW() - interval '12 hours'
                          AND p.team_pandascore_id IS DISTINCT FROM rc.source_team_id
                          AND NOT EXISTS (SELECT 1 FROM roster_changes r2
                                          WHERE r2.player_id = rc.player_id
                                            AND r2.created_at > rc.created_at)
                      ))
                      -- TTL (Gemini #53, 2026-08-28): TRANSFER_NEWS_TTL_DAYS'ten eski
                      -- kayıtlardan haber ÜRETİLMEZ. news_articles'ta ayrı bir yayın
                      -- tarihi alanı yok (yalnız created_at) → eski bir transferden
                      -- bugün üretilen haber "bugünün haberi" gibi görünüyordu.
                      -- Tarihsel kayıt roster_changes'te korunur, sadece haber
                      -- kuyruğuna girmez.
                      AND rc.transfer_date >= NOW() - make_interval(days => %s)
                    -- Türk takımı transferi önce: sitenin ana konusu, LIMIT'e takılmasın
                    ORDER BY (EXISTS (SELECT 1 FROM turk_takimlar k
                                      WHERE k.team_id IN (rc.source_team_id, rc.target_team_id))) DESC,
                             rc.transfer_date DESC
                    LIMIT %s
                    """,
                    (TRANSFER_NEWS_TTL_DAYS, limit,),
                )
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _player_form_summary(self, player_id) -> Optional[str]:
        """
        Oyuncunun son maç formu (player_match_stats varsa): ort. K/D/A, galibiyet
        oranı ve (Valorant'ta) ağırlıklı oynanan agent. Yoksa None.
        """
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT kills, deaths, assists, is_win, stats
                        FROM player_match_stats
                        WHERE player_id = %s AND kills IS NOT NULL
                        ORDER BY COALESCE(played_at, created_at) DESC
                        LIMIT 10
                        """,
                        (player_id,),
                    )
                    rows = cur.fetchall()
        except Exception:
            return None
        if not rows:
            return None
        n = len(rows)
        k = sum(r[0] or 0 for r in rows) / n
        d = sum(r[1] or 0 for r in rows) / n
        a = sum(r[2] or 0 for r in rows) / n
        wr = round(100 * sum(1 for r in rows if r[3]) / n)
        agents = [ag for r in rows if (ag := FactSheetBuilder._dominant_agent(r[4]))]
        agent_txt = f", ağırlıklı {Counter(agents).most_common(1)[0][0]}" if agents else ""
        return f"son {n} maçta ort. {k:.1f}/{d:.1f}/{a:.1f} (K/D/A), %{wr} galibiyet{agent_txt}"

    def _save_transfer(self, transfer: dict, article: dict) -> None:
        """Transfer makalesini news_articles'a yazar (content_type='transfer', match_id NULL)."""
        content = "\n\n".join(article["paragraphs"]) if isinstance(article.get("paragraphs"), list) else article.get("content", "")
        old_team = transfer.get("old_team") or "Serbest"
        # Ayrılışta yeni takım bilinmez; "Serbest" serbest bırakıldı diye okunurdu
        new_team = transfer.get("new_team") or "Kadro dışı"
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO news_articles (
                        match_id, content_type, title, summary, content, variant,
                        game_slug, tier, tournament_name, team_a_name, team_b_name,
                        team_a_logo, team_b_logo, hero_score, ekler
                    )
                    VALUES (NULL, 'transfer', %s, %s, %s, 'transfer', %s, 'C', %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        article.get("title", ""), article.get("summary", ""), content,
                        transfer.get("game"),
                        "Transfer Haberi",
                        old_team, new_team,
                        # Kapak logoları: eskiden yazılmıyordu, kapakta baş harf çıkıyordu (5 Kas raporu)
                        transfer.get("old_logo"), transfer.get("new_logo"),
                        transfer.get("player") or "",
                        # Detay sayfası takım/oyuncu bağlantısını ve atfı buradan kurar
                        # (backend/sql/news_ekler.sql).
                        Jsonb({
                            "oyuncu_id": str(transfer["player_id"]) if transfer.get("player_id") else None,
                            "eski_takim_id": transfer.get("source_team_id"),
                            "yeni_takim_id": transfer.get("target_team_id"),
                            "kaynak": transfer.get("data_source"),
                        }),
                    ),
                )
                cur.execute(
                    "UPDATE roster_changes SET news_generated = true WHERE id = %s",
                    (transfer["rc_id"],),
                )
            conn.commit()

    def generate_transfers(self, limit: int = 15) -> dict:
        """Bekleyen roster değişiklikleri için LLM transfer haberi üret."""
        rows = self._fetch_pending_transfers(limit=limit)
        logger.info("🔁 Transfer haberi üretilecek: %d", len(rows))
        stats = {"attempted": len(rows), "generated": 0, "failed": 0}

        for tr in rows:
            form = self._player_form_summary(tr["player_id"])
            fact_sheet = FactSheetBuilder.build_transfer(tr, player_form=form)
            user_prompt = (
                "Aşağıdaki transfer raporunu kullanarak Türkçe transfer haberi üret:\n\n"
                + fact_sheet
            )
            article = self._uret_makale(user_prompt, tr["rc_id"], system_prompt=TRANSFER_SYSTEM_PROMPT)
            if article is None:
                stats["failed"] += 1
                continue
            try:
                self._save_transfer(tr, article)
                stats["generated"] += 1
                logger.info("✅ Transfer haberi  %s  %s", tr.get("player"), article.get("title", "")[:50])
            except Exception as exc:
                logger.warning("⚠️  Transfer kayıt hatası rc=%s: %s", tr["rc_id"], exc)
                stats["failed"] += 1
            time.sleep(4)

        return stats

    # ── Turnuva sonuç özeti üretimi ───────────────────────────────────────────

    def _fetch_finished_tournaments(self, days_back: int = 21, limit: int = 8) -> list[dict]:
        """Yakında biten, recap'i olmayan tier S/A turnuvalar (>=4 bitmiş maç)."""
        since = (datetime.now(timezone.utc) - timedelta(days=days_back)).isoformat()
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT tn.id, tn.name, tn.tier, g.slug AS game_slug,
                           tn.league_name, tn.event_name,
                           COUNT(m.id) AS finished_count, MAX(m.scheduled_at) AS last_match
                    FROM tournaments tn
                    JOIN games g ON g.id = tn.game_id
                    JOIN matches m ON m.tournament_id = tn.id
                    WHERE UPPER(COALESCE(tn.tier,'C')) IN ('S','A')
                      AND m.status = 'finished' AND m.winner_id IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM news_articles na
                          WHERE na.tournament_id = tn.id AND na.content_type = 'tournament'
                      )
                      -- Aşama BİTMİŞ olmalı. Eskiden yalnız "≥4 bitmiş maç" aranıyordu: özet
                      -- final oynanmadan yazılıyor, o anki son maçın galibi "şampiyon" ilan
                      -- ediliyordu (Eylül-Ekim'de 10 yanlış şampiyon başlığı; UX denetimi 3 Kas).
                      -- Saati 3 günden eski takılı 'not_started' kayıtlar engel sayılmaz.
                      AND (tn.end_at IS NULL OR tn.end_at < NOW())
                      AND NOT EXISTS (
                          SELECT 1 FROM matches p
                          WHERE p.tournament_id = tn.id
                            AND p.status IN ('not_started', 'running', 'postponed')
                            AND (p.scheduled_at IS NULL OR p.scheduled_at > NOW() - INTERVAL '3 days')
                      )
                    GROUP BY tn.id, tn.name, tn.tier, g.slug, tn.league_name, tn.event_name
                    HAVING COUNT(m.id) >= 4
                       AND MAX(m.scheduled_at) >= %s AND MAX(m.scheduled_at) < NOW()
                    ORDER BY last_match DESC
                    LIMIT %s
                    """,
                    (since, limit),
                )
                cols = [d[0] for d in cur.description]
                rows = [dict(zip(cols, row)) for row in cur.fetchall()]
        # name = tam ad (haber ve kayıt için), stage = ham sahne (final mi grup mu tespiti için)
        for r in rows:
            r["stage"] = r["name"]
            r["name"] = tam_turnuva_adi(r.pop("league_name"), r.pop("event_name"), r["stage"])
        return rows

    def _fetch_tournament_context(self, tournament_id) -> dict:
        """Bitmiş maçlardan şampiyon + puan durumu + öne çıkan sonuçları çıkarır."""
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT ta.name AS a_name, tb.name AS b_name,
                           m.team_a_id, m.team_b_id, m.winner_id,
                           COALESCE(m.team_a_score,0), COALESCE(m.team_b_score,0),
                           m.prediction_team_a, m.prediction_team_b, COALESCE(m.round_info, ''),
                           ta.logo_url, tb.logo_url
                    FROM matches m
                    LEFT JOIN teams ta ON ta.id = m.team_a_id
                    LEFT JOIN teams tb ON tb.id = m.team_b_id
                    WHERE m.tournament_id = %s AND m.status='finished' AND m.winner_id IS NOT NULL
                    ORDER BY m.scheduled_at ASC, m.id ASC
                    """,
                    (tournament_id,),
                )
                rows = cur.fetchall()
        if not rows:
            return {}
        wl = defaultdict(lambda: [0, 0])  # name -> [w, l]
        upset_count = 0
        notable: list[str] = []
        logos: dict[str, str] = {}  # ad -> logo (kapak için; ad aşamada tekil)
        for a, b, aid, bid, wid, sa, sb, pa, pb, _ri, la, lb in rows:
            a = a or "Bilinmeyen"; b = b or "Bilinmeyen"
            if la: logos[a] = la
            if lb: logos[b] = lb
            a_won = str(wid) == str(aid)
            win_name, lose_name = (a, b) if a_won else (b, a)
            wl[win_name][0] += 1
            wl[lose_name][1] += 1
            if surpriz_mi(pa, pb, a_won):
                upset_count += 1
                if len(notable) < 3:
                    notable.append(f"{win_name}, favori {lose_name}'i {max(sa, sb)}-{min(sa, sb)} yendi")
        standings = sorted(
            ({"team": n, "w": w, "l": l} for n, (w, l) in wl.items()),
            key=lambda s: (s["w"] - s["l"], s["w"]), reverse=True,
        )
        # Şampiyon = FİNAL maçının galibi; "son oynanan maçın galibi" DEĞİL (3.'lük maçı
        # ya da bir çeyrek final son satır olabiliyordu). Final yoksa (grup/lig aşaması)
        # puan durumunun lideri yazılır ve final skoru verilmez.
        final_row = next((r for r in reversed(rows) if _FINAL_RE.search(r[9])), None)
        if final_row is None:
            return {
                "champion": standings[0]["team"],
                "runner_up": standings[1]["team"] if len(standings) > 1 else None,
                "final_score": None, "final_found": False,
                "standings": standings, "total_matches": len(rows),
                "notable": notable, "upset_count": upset_count, "logos": logos,
            }
        fa, fb, faid, _fbid, fwid, fsa, fsb = (final_row[0] or "Bilinmeyen", final_row[1] or "Bilinmeyen",
                                                final_row[2], final_row[3], final_row[4], final_row[5], final_row[6])
        champ = fa if str(fwid) == str(faid) else fb
        return {
            "champion": champ, "runner_up": fb if champ == fa else fa,
            "final_score": f"{max(fsa, fsb)}-{min(fsa, fsb)}", "final_found": True,
            "standings": standings, "total_matches": len(rows),
            "notable": notable, "upset_count": upset_count, "logos": logos,
        }

    def _save_tournament_recap(self, tournament: dict, ctx: dict, article: dict) -> None:
        content = "\n\n".join(article["paragraphs"]) if isinstance(article.get("paragraphs"), list) else article.get("content", "")
        champ = ctx.get("champion") or ""
        runner = ctx.get("runner_up") or ""
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO news_articles (
                        match_id, content_type, title, summary, content, variant,
                        game_slug, tier, tournament_name, tournament_id,
                        team_a_name, team_b_name, team_a_logo, team_b_logo, hero_score
                    )
                    VALUES (NULL, 'tournament', %s, %s, %s, 'tournament', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        article.get("title", ""), article.get("summary", ""), content,
                        tournament.get("game_slug"), str(tournament.get("tier") or "A").upper(),
                        tournament.get("name") or "Turnuva", tournament["id"],
                        champ, runner,
                        (ctx.get("logos") or {}).get(champ), (ctx.get("logos") or {}).get(runner),
                        f"🏆 {champ}",
                    ),
                )
            conn.commit()

    def generate_tournament_recaps(self, days_back: int = 21, limit: int = 8) -> dict:
        """Yakında biten tier S/A turnuvalar için LLM sonuç-özeti üret."""
        rows = self._fetch_finished_tournaments(days_back=days_back, limit=limit)
        logger.info("🏆 Turnuva recap üretilecek: %d", len(rows))
        stats = {"attempted": len(rows), "generated": 0, "failed": 0}
        for t in rows:
            ctx = self._fetch_tournament_context(t["id"])
            if not ctx or not ctx.get("champion"):
                stats["failed"] += 1
                continue
            fact_sheet = FactSheetBuilder.build_tournament(t, ctx)
            user_prompt = "Aşağıdaki turnuva sonuç raporunu kullanarak Türkçe recap üret:\n\n" + fact_sheet
            article = self._uret_makale(user_prompt, t["id"], system_prompt=TOURNAMENT_SYSTEM_PROMPT)
            if article is None:
                stats["failed"] += 1
                continue
            try:
                self._save_tournament_recap(t, ctx, article)
                stats["generated"] += 1
                logger.info("✅ Turnuva recap  %s  %s", t.get("name"), article.get("title", "")[:50])
            except Exception as exc:
                logger.warning("⚠️  Turnuva recap kayıt hatası %s: %s", t["id"], exc)
                stats["failed"] += 1
            time.sleep(4)
        return stats

    def _uret_makale(self, user_prompt: str, ref_id, system_prompt: str = SYSTEM_PROMPT) -> Optional[dict]:
        """LLM çağrısı + JSON + dolgu kontrolü. Dolgu varsa bir kez, bulunan ifadeler
        söylenerek yeniden yazdırılır; yine varsa o cümleler çıkarılır. Raporun kendisinde
        geçen kalıp (takım/turnuva adı) sayılmaz."""
        raw = self._generate_with_backoff(user_prompt, ref_id, system_prompt=system_prompt)
        article = self._parse_llm_json(raw) if raw else None
        if article is None:
            return None
        haric = frozenset(dolgu_bul(user_prompt))
        bulunan = makale_dolgusu(article, haric)
        yarim = yarim_baslik(article.get("title", ""))
        celiski = self._olgu_denetle(article, user_prompt, ref_id)
        uygula = DOGRULAMA_MODU == "uygula" and bool(celiski)
        if not bulunan and not yarim and not uygula:
            return yazim_duzelt(article, user_prompt)
        notlar = []
        if uygula:
            notlar.append(rapor_metni(celiski))
        if bulunan:
            logger.info("✍️  %s: dolgu var (%s), yeniden yazdırılıyor", ref_id, ", ".join(bulunan))
            notlar.append(
                "ÖNCEKİ YANITINDA YASAK İFADELER VARDI: "
                + ", ".join(f"'{b}'" for b in bulunan)
                + ". Bunları ve benzeri dolgu cümlelerini kullanmadan, yalnız rapordaki olgularla yeniden yaz."
            )
        if yarim:
            logger.info("✍️  %s: başlık yarım (%s), yeniden yazdırılıyor", ref_id, article.get("title", ""))
            notlar.append(
                f"ÖNCEKİ BAŞLIK YARIM KALDI: \"{article.get('title', '')}\". Başlık tamamlanmış bir "
                "ifade olsun; 'rağmen', 'karşı', 've', 'ile' gibi devam isteyen bir sözcükle bitmesin."
            )
        duzeltme = user_prompt + "\n\n" + "\n".join(notlar)
        raw2 = self._generate_with_backoff(duzeltme, ref_id, system_prompt=system_prompt)
        article2 = self._parse_llm_json(raw2) if raw2 else None
        if article2 is not None:
            article = article2
        kalan = makale_dolgusu(article, haric)
        if kalan:
            article, atilan = dolgu_ayikla(article, haric)
            logger.warning("✂️  %s: ikinci yanıtta da dolgu (%s), %d cümle çıkarıldı%s", ref_id,
                           ", ".join(kalan), atilan,
                           "; başlıkta kaldı" if dolgu_bul(article.get("title", ""), haric) else "")
        if yarim_baslik(article.get("title", "")):
            logger.warning("✂️  %s: ikinci yanıtta da başlık yarım: %s", ref_id, article.get("title", ""))
        if uygula:
            kalan_celiski = self._olgu_denetle(article, user_prompt, ref_id)
            if kalan_celiski:
                article, atilan = cumle_ayikla(article, kalan_celiski)
                logger.warning("✂️  %s: ikinci yanıtta da olgu çelişkisi, %d cümle çıkarıldı%s", ref_id, atilan,
                               "; başlıkta kaldı" if any(b.alan == "title" for b in kalan_celiski) else "")
        return yazim_duzelt(article, user_prompt)

    @staticmethod
    def _olgu_denetle(article: dict, user_prompt: str, ref_id) -> list:
        """Kesin olgu çelişkileri (dogrulama.denetle). Denetim hatası üretimi durdurmaz, loglanır."""
        try:
            olgular = bilgi_notunu_ayristir(bilgi_notu_bul(user_prompt))
            if not olgular.tur:
                return []
            kesin = [b for b in denetle(article, olgular) if b.agirlik == "kesin"]
        except Exception as exc:
            logger.warning("⚠️  %s: olgu denetimi çalışmadı: %s", ref_id, exc)
            return []
        for b in kesin:
            logger.info("🔎 %s: olgu çelişkisi [%s] %s: %s", ref_id, b.alan, b.tur, b.neden)
        return kesin

    # "Please retry in 47 seconds." veya "retry in 47.3s" gibi API mesajlarını yakalar
    _RETRY_AFTER_RE = re.compile(r"retry\s+in\s+([\d.]+)\s*s", re.IGNORECASE)

    # Free tier varsayılan bekleme adımları (Google'ın 30-60s cooldown'ını absorbe eder)
    _DEFAULT_WAITS = [35, 65]

    def _parse_retry_after(self, exc_str: str) -> Optional[int]:
        """Hata metninden 'Please retry in X seconds' süresini saniye cinsinden çıkarır."""
        m = self._RETRY_AFTER_RE.search(exc_str)
        if m:
            return int(float(m.group(1))) + 2  # +2s güvenlik tamponu
        return None

    def _generate_with_backoff(self, user_prompt: str, match_id, system_prompt: str = SYSTEM_PROMPT) -> Optional[str]:
        """
        LLM çağrısını 3 denemeye kadar yeniden dener.

        Bekleme süresi önceliği:
          1. API hata mesajından dinamik olarak çekilen "retry in Xs" süresi (+2s tampon)
          2. Sabit varsayılanlar: 1. hata → 35s, 2. hata → 65s
        """
        from etl.adapters.llm_adapter import LLMAdapterError

        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                raw = self._llm.generate(
                    user_prompt=user_prompt,
                    system_prompt=system_prompt,
                    response_schema=NewsArticleSchema,
                )
                return raw
            except LLMAdapterError as exc:
                exc_str = str(exc)
                if attempt >= max_retries:
                    break

                dynamic = self._parse_retry_after(exc_str)
                wait = dynamic if dynamic is not None else self._DEFAULT_WAITS[attempt - 1]

                source = f"API direktifi ({dynamic}s + 2s tampon)" if dynamic else "varsayılan"
                logger.warning(
                    "⚠️  match %s — LLM hatası (deneme %d/%d): %s | "
                    "%ds bekleniyor [%s]…",
                    match_id, attempt, max_retries, exc_str[:120], wait, source,
                )
                time.sleep(wait)

        logger.warning("❌ match %s — %d denemede yanıt alınamadı, atlanıyor.", match_id, max_retries)
        return None
