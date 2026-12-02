-- Saatlik maç senkronunu (sync-matches.yml) pg_cron'dan workflow_dispatch ile başlatır.
--
-- NEDEN (2 Aralık 2026): GitHub saatlik `schedule`'ı eliyor. Kasım sonunda iş günde 2-3 kez
-- koştu; 1 Aralık 09:50 → 2 Aralık 07:41 UTC arasında 22 saat hiç koşu olmadı (sağlık raporu
-- "sync-matches 12 saattir başarılı koşmadı"). Bu sürede yeni maçlar, tahminler ve maç
-- haberleri bekledi. Elle/API ile başlatılan koşu beklemez (sosyal işlerde 3 Kasım'dan beri
-- aynı yol: sosyal_tetik.sql). İş akışındaki schedule yedek kalır; son 50 dakikada dispatch
-- koşusu varsa `kontrol` işi atlatır.
--
-- Gerekenler: sosyal_tetik.sql'deki public.github_is_tetikle() ve Vault
-- `github_dispatch_token` (Actions: Read and write, yalnız esports-platform).
-- Deneme: select public.github_is_tetikle('sync-matches.yml');
--   sonra select status_code, content from net._http_response order by id desc limit 1; → 204
-- Geri alma: select cron.unschedule('mac-senkron-tetik');

-- pg_cron saatleri UTC. :05 → kadro işinin günlük tam tazelemesi 03 UTC saatinde kalır
-- (iş akışı `date -u +%H` = 03'e bakar).
select cron.unschedule(jobname) from cron.job where jobname = 'mac-senkron-tetik';
select cron.schedule('mac-senkron-tetik', '5 * * * *', $CRON$
    select public.github_is_tetikle('sync-matches.yml')
$CRON$);
