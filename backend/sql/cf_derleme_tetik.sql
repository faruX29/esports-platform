-- Cloudflare Pages sitesini günde bir kez yeniden derletir: pg_cron → Pages Deploy Hook.
--
-- NEDEN (9 Aralık 2026): site haritaları (sitemap*.xml) Functions'ta değil derlemede üretiliyor
-- (scripts/sitemap-uret.mjs; dinamik üretim istek başına CPU sınırını aşıyordu). Derleme yalnız
-- main'e push'ta olursa yeni maç/haber/turnuva adresleri haritaya push gelene kadar girmez.
-- Günde bir derleme ayda ~30 derleme eder (ücretsiz planda 500).
--
-- KURULUM (bir kez):
--   1) Cloudflare → Workers & Pages → fextesports → Settings → Deploy Hooks → +
--      ad: gunluk-derleme, branch: main. Verilen adres şifre gibidir (bilen derleme tetikler):
--      buraya, repoya ya da sohbete yazılmaz.
--   2) Supabase SQL Editor:
--        select vault.create_secret('<ADRES>', 'cf_deploy_hook', 'Cloudflare Pages günlük derleme');
--      (yenilerken: select vault.update_secret(id, '<ADRES>') from vault.secrets
--                   where name = 'cf_deploy_hook';)
--   3) Bu dosyayı çalıştır. Deneme: select public.cf_derleme_tetikle();
--      sonra select status_code, content from net._http_response order by id desc limit 1;
--      → 200 ve "success":true beklenir; Cloudflare'de Deployments'ta yeni derleme görünür.
-- Geri alma: select cron.unschedule('cf-derleme-tetik');

create or replace function public.cf_derleme_tetikle()
returns bigint
language plpgsql
security definer
set search_path = public
as $$
declare
    adres text;
begin
    select decrypted_secret into adres from vault.decrypted_secrets where name = 'cf_deploy_hook' limit 1;
    if adres is null then
        raise exception 'cf_deploy_hook Vault''ta yok';
    end if;

    return net.http_post(
        url     := adres,
        headers := jsonb_build_object('Content-Type', 'application/json', 'User-Agent', 'fext-pg-cron'),
        body    := '{}'::jsonb,
        timeout_milliseconds := 10000
    );
end $$;
revoke all on function public.cf_derleme_tetikle() from public, anon, authenticated;

-- pg_cron saatleri UTC. 01:00 UTC = 04:00 TSİ: gece maçları bitmiş, haber üretimi geçmiş olur.
select cron.unschedule(jobname) from cron.job where jobname = 'cf-derleme-tetik';
select cron.schedule('cf-derleme-tetik', '0 1 * * *', $CRON$
    select public.cf_derleme_tetikle()
$CRON$);
