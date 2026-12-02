-- ─────────────────────────────────────────────────────────────────────────
-- Fextopus "yeterli veri yok" işareti — 2 Aralık 2026
--
-- S/A maçında taraflardan birinin 10'dan az bitmiş maçı varsa (büyük etkinlikte
-- geçici adla oynayan takım: PandaScore yeni kimlik açar, Elo 1500'den başlar)
-- predict.py tahmin YAZMAZ: prediction_team_a/_b/_confidence NULL, geçmişi az
-- takımların id'leri bu sütuna. Sütun NULL ise tahmin ya var ya henüz yazılmadı
-- (TBD takım, sınır dışı uzak maç) — ikisini ayırmak için gerekli.
-- Okuyanlar: arayüz ("Fextopus: yeterli veri yok"), haber istemi, radar videosu,
-- saglik.py (tahminsiz sayımından düşer).
--
-- Sabit varsayılansız nullable sütun: tablo yeniden yazılmaz, anlık.
-- Sonra ana_sayfa_akisi.sql'i yeniden uygula (get_home_feed alanı döndürür).
-- Tekrar çalıştırılabilir.
-- ─────────────────────────────────────────────────────────────────────────
ALTER TABLE public.matches ADD COLUMN IF NOT EXISTS tahmin_verisiz_takimlar bigint[];

COMMENT ON COLUMN public.matches.tahmin_verisiz_takimlar IS
  'S/A maçında <10 maçlı taraf(lar): Fextopus tahmin yazmadı (predict.py YENI_TAKIM_MAC_ESIGI)';

-- PostgREST şema önbelleği yeni sütunu görsün
NOTIFY pgrst, 'reload schema';
