"""
LLM tabanlı olgu doğrulama: kural tabanlı doğrulayıcı (etl/dogrulama.py) için taban çizgisi.

Bilgi notu + haber → Gemini (üretimdeki GeminiAdapter, aynı model) → JSON çelişki listesi.
Tür kodları dogrulama.py ile aynıdır; böylece iki sistem aynı etiket CSV'sinde
karşılaştırılabilir (kappa.py: `dogrulayici` ve `llm` sütunları).

    # Ağsız boru hattı testi (sahte yanıt, dogrulama_olcum.py senaryoları)
    python arastirma/dogrulama_llm.py --kuru

    # Etiket CSV'sine 'llm' sütunu ekle (GEMINI_API_KEY gerekir, istek başına ücretli)
    python arastirma/dogrulama_llm.py --csv etiketler.csv --haberler haberler.jsonl --cikti etiketler_llm.csv

haberler.jsonl: her satır {"haber_id": ..., "bilgi_notu": "...", "haber": {"title","summary","paragraphs"}}
Eşleşme tür düzeyindedir: bir haberde LLM bir türde çelişki bulduysa o haberin o türdeki
tüm iddia satırları llm=1 olur (cümle eşleştirmesi LLM'in alıntısına güvenmeyi gerektirir).
Kural tabanlı `dogrulayici` sütunu da aynı kuralla (haber × tür) doldurulmalı ki karşılaştırma adil olsun.

Çıktıları repoya koyma: yayımlanmış haber metni içerir (repo PUBLIC).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import json
import logging
import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.setdefault('PANDASCORE_TOKEN', 'x')
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')

logger = logging.getLogger('dogrulama_llm')

# dogrulama.py'deki ekle('<tur>', ...) kodlarıyla birebir aynı
TURLER = (
    'skor', 'skor_sirasi', 'anlam', 'harita', 'yuzde', 'yuzde_takim', 'kda', 'oyuncu_kda',
    'istatistik', 'tarih', 'gun', 'goreli_zaman', 'saat', 'seri', 'surpriz', 'elenme',
    'sampiyon', 'favori', 'onizleme_sonuc', 'transfer_neden', 'oyun', 'takim', 'galip',
)

ZAMAN_ASIMI_SN = 60

SISTEM_ISTEMI = """Sen bir olgu denetçisisin. Sana bir BİLGİ NOTU ve o nottan yazılmış bir HABER verilecek.
Görevin: haberde bilgi notuyla ÇELİŞEN her iddiayı bulmak.

Kurallar:
- Yalnız bilgi notuyla açıkça çelişen iddiaları yaz. Notta olmayan ama çelişmeyen bilgiyi yazma.
- Üslup, dil bilgisi ya da abartıyı değerlendirme; yalnız olgulara bak.
- Skorun yönüne dikkat et: "A, B'yi 1-2 yendi" galibin skoru küçük yazıldığı için çelişkidir.
- Her çelişki için tür kodunu yalnız şu listeden seç: {turler}
- Hiç çelişki yoksa boş liste döndür.

Yanıtın yalnız şu biçimde JSON olsun:
{{"celiskiler": [{{"tur": "<kod>", "ifade": "<haberden kısa alıntı>", "neden": "<notta ne yazıyor>"}}]}}"""


@dataclass(frozen=True)
class LLMBulgu:
    tur: str
    ifade: str
    neden: str


class LLMYanitHatasi(Exception):
    """LLM yanıtı beklenen JSON şemasına uymuyor."""


def istem_kur(bilgi_notu: str, haber: dict) -> tuple[str, str]:
    metin = '\n'.join([haber.get('title', ''), haber.get('summary', ''), *haber.get('paragraphs', [])])
    sistem = SISTEM_ISTEMI.format(turler=', '.join(TURLER))
    kullanici = f"BİLGİ NOTU:\n{bilgi_notu}\n\nHABER:\n{metin}"
    return sistem, kullanici


def yaniti_ayristir(ham: str) -> list[LLMBulgu]:
    """Bozuk JSON ya da şemaya uymayan yanıt hata fırlatır; bilinmeyen tür loglanıp atılır."""
    metin = ham.strip()
    if metin.startswith('```'):
        metin = metin.strip('`')
        metin = metin[metin.find('{'):]
    try:
        veri = json.loads(metin)
    except json.JSONDecodeError as e:
        raise LLMYanitHatasi(f'JSON çözülemedi: {e}; yanıtın başı: {ham[:120]!r}') from e
    if not isinstance(veri, dict) or not isinstance(veri.get('celiskiler'), list):
        raise LLMYanitHatasi(f'"celiskiler" listesi yok: {ham[:120]!r}')
    bulgular = []
    for c in veri['celiskiler']:
        if not isinstance(c, dict) or 'tur' not in c:
            raise LLMYanitHatasi(f'geçersiz çelişki öğesi: {c!r}')
        tur = str(c['tur']).strip()
        if tur not in TURLER:
            logger.warning('LLM bilinmeyen tür döndürdü, atlandı: %r (%r)', tur, c.get('ifade'))
            continue
        bulgular.append(LLMBulgu(tur, str(c.get('ifade', '')), str(c.get('neden', ''))))
    return bulgular


def llm_denetle(bilgi_notu: str, haber: dict, adapter, zaman_asimi: float = ZAMAN_ASIMI_SN) -> list[LLMBulgu]:
    sistem, kullanici = istem_kur(bilgi_notu, haber)
    havuz = cf.ThreadPoolExecutor(max_workers=1)
    try:
        is_ = havuz.submit(adapter.generate, kullanici, sistem)
        try:
            ham = is_.result(timeout=zaman_asimi)
        except cf.TimeoutError as e:
            raise TimeoutError(f'LLM {zaman_asimi} sn içinde yanıt vermedi') from e
    finally:
        havuz.shutdown(wait=False, cancel_futures=True)
    return yaniti_ayristir(ham)


# ── Sahte adaptör: ağsız boru hattı testi ────────────────────────────────────

class SahteAdapter:
    """Yanıtı kural tabanlı doğrulayıcıdan üretir. Amaç LLM'i ölçmek DEĞİL, istem kurma →
    yanıt ayrıştırma → tür eşleme zincirini ağsız sınamak. Arada bir bozuk yanıt da üretir."""

    def __init__(self, bilinen):
        from etl.dogrulama import bilgi_notunu_ayristir, denetle
        self._ayristir, self._denetle, self._bilinen = bilgi_notunu_ayristir, denetle, bilinen
        self.cagri = 0

    def generate(self, user_prompt, system_prompt=None, response_schema=None):
        self.cagri += 1
        assert system_prompt and 'celiskiler' in system_prompt
        notu, _, metin = user_prompt.partition('\n\nHABER:\n')
        notu = notu.removeprefix('BİLGİ NOTU:\n')
        satirlar = metin.split('\n')
        haber = {'title': satirlar[0], 'summary': satirlar[1] if len(satirlar) > 1 else '',
                 'paragraphs': satirlar[2:]}
        b = self._denetle(haber, self._ayristir(notu), self._bilinen)
        govde = json.dumps({'celiskiler': [{'tur': x.tur, 'ifade': x.ifade, 'neden': x.neden} for x in b]},
                           ensure_ascii=False)
        return f'```json\n{govde}\n```' if self.cagri % 3 == 0 else govde   # çit içinde yanıt da gelir


def kuru_calistir() -> int:
    from arastirma.dogrulama_olcum import SENARYOLAR, MUTASYONLAR, BILINEN, m_oyuncu_kda, m_yuzde_takim
    ad = SahteAdapter(BILINEN)
    haber_sayisi = bulgu_sayisi = 0
    for sad, notu, haber in SENARYOLAR:
        for mad, fn, _ in MUTASYONLAR[:6]:
            yeni = fn(haber, notu) if fn in (m_oyuncu_kda, m_yuzde_takim) else fn(haber)
            for h in (haber, yeni):
                if h is None:
                    continue
                b = llm_denetle(notu, h, ad, zaman_asimi=5)
                haber_sayisi += 1
                bulgu_sayisi += len(b)
    # Hata yolları
    for bozuk in ('değil json', '{"x": 1}', '{"celiskiler": [1]}'):
        try:
            yaniti_ayristir(bozuk)
        except LLMYanitHatasi:
            pass
        else:
            raise AssertionError(f'bozuk yanıt kabul edildi: {bozuk}')
    assert yaniti_ayristir('{"celiskiler": [{"tur": "uydurma", "ifade": "x"}]}') == []

    class Yavas:
        def generate(self, *a, **k):
            import time
            time.sleep(2)
            return '{"celiskiler": []}'
    try:
        llm_denetle('n', {'title': 't'}, Yavas(), zaman_asimi=0.2)
    except TimeoutError:
        pass
    else:
        raise AssertionError('zaman aşımı çalışmadı')
    print(f'kuru: {haber_sayisi} haber, {bulgu_sayisi} bulgu, {ad.cagri} çağrı; '
          f'bozuk yanıt ve zaman aşımı yolları geçti')
    return 0


# ── Etiket CSV'sine 'llm' sütunu ─────────────────────────────────────────────

def csv_isle(csv_yol: str, haberler_yol: str, cikti_yol: str, zaman_asimi: float) -> int:
    from etl.adapters.llm_adapter import GeminiAdapter
    adapter = GeminiAdapter()
    haberler = {}
    with open(haberler_yol, encoding='utf-8') as f:
        for i, satir in enumerate(f, 1):
            if satir.strip():
                h = json.loads(satir)
                haberler[str(h['haber_id'])] = h
    with open(csv_yol, newline='', encoding='utf-8') as f:
        okuyucu = csv.DictReader(f)
        alanlar = list(okuyucu.fieldnames or [])
        satirlar = list(okuyucu)
    if 'llm' not in alanlar:
        alanlar.append('llm')

    hata = 0
    llm_turleri: dict[str, set[str] | None] = {}
    for hid in sorted({s['haber_id'] for s in satirlar}):
        h = haberler.get(hid)
        if h is None:
            logger.error('haber_id=%s haberler dosyasında yok', hid)
            llm_turleri[hid] = None
            hata += 1
            continue
        try:
            b = llm_denetle(h['bilgi_notu'], h['haber'], adapter, zaman_asimi)
            llm_turleri[hid] = {x.tur for x in b}
            logger.info('haber %s: %d çelişki', hid, len(b))
        except Exception as e:   # her haberi dene, hatayı logla ve say
            logger.error('haber %s LLM denetimi başarısız: %s', hid, e)
            llm_turleri[hid] = None
            hata += 1
    for s in satirlar:
        t = llm_turleri.get(s['haber_id'])
        s['llm'] = '' if t is None else ('1' if s['tur'] in t else '0')
    with open(cikti_yol, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=alanlar)
        w.writeheader()
        w.writerows(satirlar)
    print(f'{len(llm_turleri)} haber işlendi, {hata} hata → {cikti_yol}')
    return 1 if hata else 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--kuru', action='store_true')
    ap.add_argument('--csv')
    ap.add_argument('--haberler')
    ap.add_argument('--cikti')
    ap.add_argument('--zaman-asimi', type=float, default=ZAMAN_ASIMI_SN)
    ar = ap.parse_args()
    if ar.kuru:
        return kuru_calistir()
    if not (ar.csv and ar.haberler and ar.cikti):
        ap.error('--kuru ya da --csv + --haberler + --cikti gerekli')
    return csv_isle(ar.csv, ar.haberler, ar.cikti, ar.zaman_asimi)


if __name__ == '__main__':
    sys.exit(main())
