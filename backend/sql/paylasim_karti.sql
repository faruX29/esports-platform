-- Paylaşım kartları (og:image): maç ve haber için önceden çizilmiş 1200x630 JPEG.
--
-- Neden: Cloudflare Functions'ta istek başına 10 ms CPU var; eski `@vercel/og` kartı
-- ~1,7 sn harcıyordu. Kartı GitHub Actions çizer (social/kart.py, sync-matches.yml),
-- Edge Function `paylasim-karti` bu kovaya koyar, adres aşağıdaki sütunlara yazılır,
-- bot HTML'i (frontend/lib/botHtml.js) og:image yapar; boşsa og-default.jpg.
--
-- Yol: mac/<maç id>-<içerik özeti>.jpg, haber/<haber uuid>-<içerik özeti>.jpg.
-- Özet skor/durum/tahmin/başlıkla değişir → yeni dosya (önbellek sorunu yok), eskisi silinir.
-- Tekrar çalıştırılabilir.

-- ── 1) Public kova (yazma yalnız service_role: politika yok) ──────────────
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('paylasim', 'paylasim', true, 1048576, array['image/jpeg'])
on conflict (id) do update
  set public = true,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;

-- ── 2) Kart adresleri ────────────────────────────────────────────────────
alter table public.matches       add column if not exists kart_url text;
alter table public.news_articles add column if not exists kart_url text;
