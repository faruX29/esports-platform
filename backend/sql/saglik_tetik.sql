-- Günlük sağlık raporunu (saglik.yml) pg_cron'dan workflow_dispatch ile 08:00 TSİ'de başlatır.
--
-- NEDEN (9 Aralık 2026): 08:00'e (05 UTC) kurulu GitHub schedule'ı 26 Kas–8 Ara arası
-- 13 günde 12 kez koştu (bir gün hiç), 10'u 16:53–02:27 TSİ arasında başladı. "SORUN"
-- e-postası 9-18 saat geç gelebiliyordu. Elle/API ile başlatılan koşu beklemez (sosyal_tetik.sql, mac_senkron_tetik.sql).
-- İş akışındaki schedule yedek kalır; son 20 saatte dispatch koşusu varsa `kontrol` işi atlatır
-- (gecikme 18,5 saati buldu; ertesi günün tetiği 24 saat sonra).
--
-- her_zaman=false: workflow_dispatch girdisinin öntanımı true (elle deneme için); tetik
-- false geçer → e-posta yalnız sorun varsa ya da Pazartesi gider (schedule'daki gibi).
--
-- Gerekenler: sosyal_tetik.sql'deki public.github_is_tetikle() ve Vault
-- `github_dispatch_token` (Actions: Read and write, yalnız esports-platform).
-- Deneme: select public.github_is_tetikle('saglik.yml', '{"her_zaman": "false"}');
--   sonra select status_code, content from net._http_response order by id desc limit 1; → 204
-- Geri alma: select cron.unschedule('saglik-tetik');

-- pg_cron saatleri UTC.
select cron.unschedule(jobname) from cron.job where jobname = 'saglik-tetik';
select cron.schedule('saglik-tetik', '0 5 * * *', $CRON$
    select public.github_is_tetikle('saglik.yml', '{"her_zaman": "false"}'::jsonb)
$CRON$);
