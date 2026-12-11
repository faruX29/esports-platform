"""İnsan etiketlemesi: iki etiketleyici arasındaki uyum (Cohen's kappa) ve
doğrulayıcının insan altın etiketine karşı precision / recall / F1'i.

Girdi: CSV, her satır bir iddia (cümle + iddia türü).
  Zorunlu sütunlar: haber_id, cumle_no, tur, etiket_1, etiket_2
  İsteğe bağlı:     altin (uzlaşma etiketi), dogrulayici ve llm (1 = sistem çelişki buldu)
  Etiket değerleri: dogru | yanlis | dogrulanamaz

Kullanım:
  python arastirma/kappa.py etiketler.csv
  python arastirma/kappa.py etiketler.csv --tur-bazinda
  python arastirma/kappa.py --deneme        # sentetik veriyle kendini sınar

Çıktıyı repoya koyma: etiket dosyası yayımlanmış haber cümleleri içerir (repo PUBLIC).
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
from collections import Counter, defaultdict

ETIKETLER = ("dogru", "yanlis", "dogrulanamaz")


def cohen_kappa(a: list[str], b: list[str]) -> float:
    """İki etiket dizisi için Cohen's kappa. Tüm etiketler aynıysa (pe=1) 1.0 döner."""
    if len(a) != len(b):
        raise ValueError("etiket dizileri aynı uzunlukta olmalı")
    n = len(a)
    if n == 0:
        raise ValueError("boş etiket dizisi")
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if pe == 1:
        return 1.0
    return (po - pe) / (1 - pe)


def kappa_yorumu(k: float) -> str:
    # Landis & Koch (1977) ölçeği
    if k < 0:
        return "uyum yok"
    for esik, ad in ((0.20, "çok zayıf"), (0.40, "zayıf"), (0.60, "orta"),
                     (0.80, "iyi"), (1.00, "çok iyi")):
        if k <= esik:
            return ad
    return "çok iyi"


def prf(altin: list[str], tahmin: list[int]) -> dict:
    """Pozitif sınıf = 'yanlis' (gerçek hata). 'dogrulanamaz' satırları dışarıda bırakılır."""
    tp = fp = fn = tn = 0
    for g, t in zip(altin, tahmin):
        if g == "dogrulanamaz":
            continue
        hata = g == "yanlis"
        if t and hata:
            tp += 1
        elif t and not hata:
            fp += 1
        elif not t and hata:
            fn += 1
        else:
            tn += 1
    p = tp / (tp + fp) if tp + fp else float("nan")
    r = tp / (tp + fn) if tp + fn else float("nan")
    f1 = 2 * p * r / (p + r) if p == p and r == r and p + r else float("nan")
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": p, "recall": r, "f1": f1}


def oku(yol: str) -> list[dict]:
    with open(yol, newline="", encoding="utf-8") as f:
        satirlar = list(csv.DictReader(f))
    gerekli = {"haber_id", "cumle_no", "tur", "etiket_1", "etiket_2"}
    eksik = gerekli - set(satirlar[0].keys() if satirlar else ())
    if eksik:
        sys.exit(f"Eksik sütun: {', '.join(sorted(eksik))}")
    for i, s in enumerate(satirlar, start=2):
        for alan in ("etiket_1", "etiket_2", "altin"):
            v = (s.get(alan) or "").strip()
            if alan == "altin" and not v:
                continue
            if v not in ETIKETLER:
                sys.exit(f"{i}. satır, {alan}: geçersiz etiket '{v}'")
    return satirlar


def rapor(satirlar: list[dict], tur_bazinda: bool) -> None:
    a = [s["etiket_1"].strip() for s in satirlar]
    b = [s["etiket_2"].strip() for s in satirlar]
    k = cohen_kappa(a, b)
    print(f"İddia sayısı: {len(satirlar)}")
    print(f"Cohen's kappa: {k:.3f} ({kappa_yorumu(k)})")
    print(f"Ham uyum: {sum(x == y for x, y in zip(a, b)) / len(a):.1%}")

    if tur_bazinda:
        gruplar = defaultdict(list)
        for s in satirlar:
            gruplar[s["tur"]].append(s)
        print("\nTür bazında kappa:")
        for tur, g in sorted(gruplar.items()):
            kk = cohen_kappa([x["etiket_1"].strip() for x in g], [x["etiket_2"].strip() for x in g])
            print(f"  {tur:<16} n={len(g):<4} kappa={kk:.3f}")

    # Sistem sütunları: kural tabanlı (dogrulayici) ve LLM tabanlı (llm, dogrulama_llm.py üretir)
    for sutun, ad in (("dogrulayici", "Kural tabanlı doğrulayıcı"), ("llm", "LLM tabanlı doğrulama")):
        altinli = [s for s in satirlar if (s.get("altin") or "").strip() and (s.get(sutun) or "").strip()]
        if not altinli:
            continue
        m = prf([s["altin"].strip() for s in altinli], [int(s[sutun]) for s in altinli])
        print(f"\n{ad} (pozitif = gerçek hata, doğrulanamaz hariç; n={len(altinli)}):")
        print(f"  TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']}")
        print(f"  precision={m['precision']:.3f} recall={m['recall']:.3f} F1={m['f1']:.3f}")


def deneme() -> None:
    # Bilinen değerler: Cohen (1960) tarzı küçük örnek
    a = ["dogru"] * 20 + ["yanlis"] * 5 + ["dogru"] * 10 + ["yanlis"] * 15
    b = ["dogru"] * 20 + ["dogru"] * 5 + ["yanlis"] * 10 + ["yanlis"] * 15
    k = cohen_kappa(a, b)
    # po = 35/50 = 0.7; pe = (30*25 + 20*25)/2500 = 0.5; kappa = 0.4
    assert abs(k - 0.4) < 1e-9, k
    assert cohen_kappa(["dogru"] * 5, ["dogru"] * 5) == 1.0
    m = prf(["yanlis", "yanlis", "dogru", "dogru", "dogrulanamaz"], [1, 0, 1, 0, 1])
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (1, 1, 1, 1), m
    assert abs(m["f1"] - 0.5) < 1e-9
    # Rastgele etiketleyiciler kappa ≈ 0 vermeli
    rnd = random.Random(7)
    x = [rnd.choice(ETIKETLER) for _ in range(5000)]
    y = [rnd.choice(ETIKETLER) for _ in range(5000)]
    assert abs(cohen_kappa(x, y)) < 0.05
    print("deneme: tüm kontroller geçti")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?")
    ap.add_argument("--tur-bazinda", action="store_true")
    ap.add_argument("--deneme", action="store_true")
    ar = ap.parse_args()
    if ar.deneme:
        deneme()
        return
    if not ar.csv:
        ap.error("CSV yolu ya da --deneme gerekli")
    rapor(oku(ar.csv), ar.tur_bazinda)


if __name__ == "__main__":
    main()
