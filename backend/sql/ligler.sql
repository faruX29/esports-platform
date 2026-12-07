-- Kalıcı lig sayfaları: /lig/<slug> (ör. /lig/worlds, /lig/vct-emea)
--
-- Sorun: turnuva sayfaları yıl + aşama başına ayrı ("Worlds 2025 · Playoffs"); "worlds
-- fikstür" araması geçen yılın aşamasına gidiyordu. Lig sayfası adresi hiç değişmez ve
-- ligin EN GÜNCEL etkinliğinin tüm aşamalarını (Play-In / Group / Playoffs) tek sayfada
-- gösterir. Etkinlik değişince (Worlds 2026 → 2027) sayfa kendiliğinden yenisine geçer.
--
-- PandaScore hiyerarşisi League → Serie → Tournament. Bizde lig kimliği saklanmıyor;
-- tournaments.league_name (league.name) + event_name (serie.full_name) metni var.
-- VCT tek "league" altında Americas/EMEA/Masters/Champions/Game Changers'ı topluyor →
-- lig = (oyun, league_name, event_name deseni). Tanımlar bu tabloda; SPA, bot HTML
-- (middleware) ve sitemap aynı RPC'leri okur, eşleme tek yerde kalır.
-- Tekrar çalıştırılabilir.

-- 1) Eksik lig/etkinlik adlarını maçın ham verisinden doldur ------------------------
-- Ağustos 2026 ortasına kadar senkronun bir yolu bu iki kolonu boş yazıyordu (yalnız
-- B/C/D turnuvalar; S/A'nın hepsi dolu). Boş kalanlarda TCL ve VCL Türkiye gibi Türk
-- ligleri de var. Yalnız NULL olan doldurulur; dolu değere dokunulmaz.
WITH kaynak AS (
    SELECT DISTINCT ON (m.tournament_id)
           m.tournament_id,
           NULLIF(m.raw_data->'league'->>'name', '')     AS lig,
           NULLIF(m.raw_data->'serie'->>'full_name', '') AS etkinlik
    FROM public.matches m
    WHERE m.raw_data ? 'league' AND m.tournament_id IS NOT NULL
    ORDER BY m.tournament_id, m.updated_at DESC NULLS LAST
)
UPDATE public.tournaments t
SET league_name = COALESCE(t.league_name, k.lig),
    event_name  = COALESCE(t.event_name, k.etkinlik)
FROM kaynak k
WHERE k.tournament_id = t.id
  AND ((t.league_name IS NULL AND k.lig IS NOT NULL)
    OR (t.event_name IS NULL AND k.etkinlik IS NOT NULL));

-- 2) Lig tanımları ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ligler (
    slug           text PRIMARY KEY CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    ad             text NOT NULL,              -- sayfa başlığı: "<ad> <yıl> Fikstür, ..."
    oyun           text NOT NULL,              -- games.slug: lol | valorant | csgo
    league_name    text NOT NULL,              -- tournaments.league_name ile TAM eşleşme
    etkinlik_desen text,                       -- event_name ~* desen (NULL = hepsi)
    haric_desen    text,                       -- event_name !~* desen (elemeler vb.)
    sira           int  NOT NULL DEFAULT 100,  -- listelerde sıra; bir turnuva iki lige uyarsa küçük olan
    aktif          boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.ligler ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ligler_oku ON public.ligler;
CREATE POLICY ligler_oku ON public.ligler FOR SELECT USING (true);
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.ligler FROM anon, authenticated;
GRANT SELECT ON public.ligler TO anon, authenticated;

-- İlk tur: S/A ligler + Türk takımlarının oynadığı ligler (TCL, VCL Türkiye/EMEA,
-- EMEA Masters, TESFED). Desenler 29 Ekim 2026'daki etkinlik adlarına göre.
INSERT INTO public.ligler (slug, ad, oyun, league_name, etkinlik_desen, haric_desen, sira) VALUES
    ('worlds',          'Worlds',              'lol',      'Worlds',                  NULL, NULL, 10),
    ('msi',             'MSI',                 'lol',      'Mid-Season Invitational', NULL, NULL, 11),
    ('first-stand',     'First Stand',         'lol',      'First Stand',             NULL, NULL, 12),
    ('lck',             'LCK',                 'lol',      'LCK',                     NULL, 'qualifier|promotion', 13),
    ('lpl',             'LPL',                 'lol',      'LPL',                     NULL, 'qualifier|promotion|regional finals', 14),
    ('lec',             'LEC',                 'lol',      'LEC',                     NULL, 'qualifier|promotion', 15),
    ('lcs',             'LCS',                 'lol',      'LCS',                     NULL, 'qualifier|promotion', 16),
    ('cblol',           'CBLOL',               'lol',      'CBLOL',                   NULL, 'qualifier|promotion', 17),
    ('lcp',             'LCP',                 'lol',      'LCP',                     NULL, 'qualifier|promotion', 18),
    ('tcl',             'TCL',                 'lol',      'TCL',                     NULL, 'qualifier|promotion', 5),
    ('emea-masters',    'EMEA Masters',        'lol',      'EMEA Masters',            NULL, 'qualifier', 19),
    ('vct-champions',   'VCT Champions',       'valorant', 'VCT', '^champions \d{4}', NULL, 20),
    ('vct-masters',     'VCT Masters',         'valorant', 'VCT', '^masters ',        NULL, 21),
    -- Yalnız partner ligi ("EMEA Kickoff 2027", "EMEA Stage 1 2026"). Kasım 2026'da
    -- "EMEA Kickoff: Türkiye - Qualifier 2027" gibi bölge elemeleri de aynı ön eki
    -- taşıdı ve C/D seviyeli eleme, lig sayfasının güncel etkinliği oldu (23 Kas).
    ('vct-emea',        'VCT EMEA',            'valorant', 'VCT', '^emea (kickoff|stage)( \d)? \d{4}$',     NULL, 22),
    ('vct-americas',    'VCT Americas',        'valorant', 'VCT', '^americas (kickoff|stage)( \d)? \d{4}$', NULL, 23),
    ('vct-pacific',     'VCT Pacific',         'valorant', 'VCT', '^pacific (kickoff|stage)( \d)? \d{4}$',  NULL, 24),
    ('vct-china',       'VCT China',           'valorant', 'VCT', '^china (kickoff|stage)( \d)? \d{4}$',    NULL, 25),
    ('vcl-turkiye',     'VCL Türkiye Birlik',  'valorant', 'VCL', '^t(ü|u)rkiye',              'qualifier', 6),
    ('vcl-emea',        'VCL EMEA',            'valorant', 'VCL', '^emea: (kickoff|stage)',    NULL, 26),
    ('iem',             'IEM',                 'csgo',     'IEM',                     NULL, 'qualifier', 30),
    ('esl-pro-league',  'ESL Pro League',      'csgo',     'ESL Pro League',          NULL, 'qualifier|conference', 31),
    ('blast-open',      'BLAST Open',          'csgo',     'BLAST Open',              NULL, 'qualifier', 32),
    ('pgl',             'PGL',                 'csgo',     'PGL',                     NULL, 'qualifier', 33),
    ('pgl-masters',     'PGL Masters',         'csgo',     'PGL Masters',             NULL, 'qualifier', 34),
    ('starseries',      'StarLadder StarSeries', 'csgo',   'StarLadder StarSeries',   NULL, 'qualifier', 35),
    ('thunderpick',     'Thunderpick World Championship', 'csgo', 'Thunderpick World Championship', '^\d{4}$', NULL, 36),
    ('tesfed',          'TESFED League',         'csgo',     'TESFED League',           NULL, 'qualifier', 7)
ON CONFLICT (slug) DO UPDATE SET
    ad = EXCLUDED.ad, oyun = EXCLUDED.oyun, league_name = EXCLUDED.league_name,
    etkinlik_desen = EXCLUDED.etkinlik_desen, haric_desen = EXCLUDED.haric_desen, sira = EXCLUDED.sira;

CREATE INDEX IF NOT EXISTS tournaments_league_name_idx ON public.tournaments (league_name);

-- Türk ligi: /tournaments'ta tier'dan bağımsız hep görünür (TCL ve TESFED tier D,
-- VCL Türkiye C), lig şeridinde oyun grubunun başında ve TR rozetiyle durur.
-- Yeni Türk ligi = satırda turk = true; kod değişmez.
ALTER TABLE public.ligler ADD COLUMN IF NOT EXISTS turk boolean NOT NULL DEFAULT false;
UPDATE public.ligler SET turk = true
WHERE slug IN ('tcl', 'vcl-turkiye', 'tesfed') AND NOT turk;

-- Birden çok organizatöre yayılan lig (CS2 Major: PGL Major, IEM "Cologne Major",
-- StarLadder Major, BLAST.tv Major, Perfect World Major ...). ad_desen doluysa
-- league_name aranmaz; desen "<league_name> <event_name>" metnine uygulanır.
-- Etkinlikler (league_name, event_name) çiftiyle gruplanır (lig_sayfasi).
ALTER TABLE public.ligler ADD COLUMN IF NOT EXISTS ad_desen text;
ALTER TABLE public.ligler ALTER COLUMN league_name DROP NOT NULL;
ALTER TABLE public.ligler DROP CONSTRAINT IF EXISTS ligler_lig_ya_da_desen;
ALTER TABLE public.ligler ADD CONSTRAINT ligler_lig_ya_da_desen
    CHECK (league_name IS NOT NULL OR ad_desen IS NOT NULL);

-- 23 Kasım 2026: CS2 Major (PGL Major Singapore hiçbir lige bağlı değildi) ve VCT
-- Türkiye elemeleri (yukarıdaki sıkılaşan vct-emea deseni artık bunları almıyor).
-- Major'ın sırası IEM/PGL'den küçük: Cologne Major'ın turnuva sayfası buraya bağlanır,
-- /lig/iem yine Cologne Major'ı önceki etkinliklerinde gösterir.
INSERT INTO public.ligler (slug, ad, oyun, league_name, ad_desen, etkinlik_desen, haric_desen, sira, turk) VALUES
    ('cs2-major',             'CS2 Major',             'csgo',     NULL,  '\mmajor\M', NULL, 'qualifier|rmr|last chance', 29, false),
    ('vct-turkiye-elemeleri', 'VCT Türkiye Elemeleri', 'valorant', 'VCT', NULL, '^emea kickoff: t(ü|u)rkiye', NULL, 8, true)
ON CONFLICT (slug) DO UPDATE SET
    ad = EXCLUDED.ad, oyun = EXCLUDED.oyun, league_name = EXCLUDED.league_name, ad_desen = EXCLUDED.ad_desen,
    etkinlik_desen = EXCLUDED.etkinlik_desen, haric_desen = EXCLUDED.haric_desen, sira = EXCLUDED.sira,
    turk = EXCLUDED.turk;

-- 7 Aralık 2026: BLAST Bounty ve BLAST Rivals (Major sonrası ilk S/A etkinlikler; hiçbir
-- lige bağlı değildi). Bounty'nin ilk sezonu "BLAST Premier: Bounty season 1 2025" adıyla
-- geldi → ad_desen; kapalı eleme haric_desen ile dışarıda.
INSERT INTO public.ligler (slug, ad, oyun, league_name, ad_desen, etkinlik_desen, haric_desen, sira, turk) VALUES
    ('blast-bounty', 'BLAST Bounty', 'csgo', NULL,           '^blast (premier )?bounty', NULL, 'qualifier', 37, false),
    ('blast-rivals', 'BLAST Rivals', 'csgo', 'BLAST Rivals', NULL,                       NULL, 'qualifier', 38, false)
ON CONFLICT (slug) DO UPDATE SET
    ad = EXCLUDED.ad, oyun = EXCLUDED.oyun, league_name = EXCLUDED.league_name, ad_desen = EXCLUDED.ad_desen,
    etkinlik_desen = EXCLUDED.etkinlik_desen, haric_desen = EXCLUDED.haric_desen, sira = EXCLUDED.sira,
    turk = EXCLUDED.turk;

-- 3) Eşleme kuralı (tek yer) ----------------------------------------------------------
CREATE OR REPLACE FUNCTION public.lig_eslesir(l public.ligler, p_oyun text, p_lig text, p_etkinlik text)
RETURNS boolean
LANGUAGE sql IMMUTABLE
SET search_path = public
AS $$
    SELECT l.aktif
       AND l.oyun = p_oyun
       AND CASE WHEN l.ad_desen IS NULL THEN l.league_name = p_lig
                ELSE COALESCE(p_lig, '') || ' ' || COALESCE(p_etkinlik, '') ~* l.ad_desen END
       AND (l.etkinlik_desen IS NULL OR COALESCE(p_etkinlik, '') ~* l.etkinlik_desen)
       AND (l.haric_desen    IS NULL OR COALESCE(p_etkinlik, '') !~* l.haric_desen)
$$;

-- 4) Lig sayfası: güncel etkinlik + aşamaları + önceki etkinlikler --------------------
-- Güncel etkinlik: başlamış (ya da 7 gün içinde başlayacak) etkinliklerin en yenisi;
-- hiçbiri yoksa ilk başlayacak olan. Böylece yeni sezon tanımlanır tanımlanmaz değil,
-- başlamasına bir hafta kala sayfa ona geçer.
CREATE OR REPLACE FUNCTION public.lig_sayfasi(p_slug text)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = public
AS $$
    WITH l AS (
        SELECT * FROM ligler WHERE slug = p_slug AND aktif
    ),
    -- Tarihi boş turnuvada (begin_at/start_date ikisi de NULL; TCL Summer 2025) tarih
    -- maçlarından: yoksa "Önceki etkinlikler"de sona düşüp 12'lik sınırda kesiliyordu
    -- (18 Kas). idx_matches_tournament; yalnız tarihsiz turnuvada sorulur.
    t AS (
        SELECT tr.*,
               COALESCE(tr.begin_at, tr.start_date,
                        (SELECT min(m.scheduled_at) FROM matches m WHERE m.tournament_id = tr.id)) AS bas,
               COALESCE(tr.end_at, tr.end_date,
                        CASE WHEN tr.begin_at IS NULL AND tr.start_date IS NULL
                             THEN (SELECT max(m.scheduled_at) FROM matches m WHERE m.tournament_id = tr.id) END) AS son
        FROM l
        JOIN games g ON g.slug = l.oyun
        JOIN tournaments tr ON tr.game_id = g.id
                           AND (tr.league_name = l.league_name OR l.ad_desen IS NOT NULL)
        WHERE lig_eslesir(l, g.slug, tr.league_name, tr.event_name)
    ),
    -- Etkinlik = (league_name, event_name): çok organizatörlü ligde "Major 2018" hem
    -- ELEAGUE'de hem FACEIT'te var.
    e AS (
        SELECT league_name, event_name, MIN(bas) AS bas, MAX(son) AS son,
               (ARRAY_AGG(id ORDER BY bas NULLS LAST, id))[1] AS ilk_turnuva
        FROM t GROUP BY league_name, event_name
    ),
    sec AS (
        SELECT * FROM e
        ORDER BY (bas <= now() + interval '7 days') DESC NULLS LAST,
                 CASE WHEN bas <= now() + interval '7 days' THEN bas END DESC NULLS LAST,
                 bas ASC NULLS LAST
        LIMIT 1
    )
    SELECT jsonb_build_object(
        'slug', l.slug,
        'ad', l.ad,
        'oyun', l.oyun,
        'turk', l.turk,
        'league_name', COALESCE(s.league_name, l.league_name),
        'etkinlik', s.event_name,
        'yil', COALESCE(substring(s.event_name FROM '(\d{4})\D*$'), to_char(s.bas, 'YYYY')),
        'baslangic', s.bas,
        'bitis', s.son,
        'turnuvalar', COALESCE((
            SELECT jsonb_agg(jsonb_build_object(
                       'id', t.id, 'name', t.name, 'tier', t.tier, 'region', t.region,
                       'begin_at', t.bas, 'end_at', t.son,
                       'league_name', t.league_name, 'event_name', t.event_name,
                       'display_name', t.display_name)
                   ORDER BY t.bas NULLS LAST, t.name)
            FROM t WHERE t.league_name IS NOT DISTINCT FROM s.league_name
                     AND t.event_name IS NOT DISTINCT FROM s.event_name
        ), '[]'::jsonb),
        'gecmis', COALESCE((
            SELECT jsonb_agg(jsonb_build_object('league_name', x.league_name, 'etkinlik', x.event_name,
                                                'baslangic', x.bas, 'turnuva_id', x.ilk_turnuva)
                   ORDER BY x.bas DESC NULLS LAST)
            FROM (SELECT * FROM e WHERE (e.league_name, e.event_name) IS DISTINCT FROM (s.league_name, s.event_name)
                  ORDER BY bas DESC NULLS LAST LIMIT 12) x
        ), '[]'::jsonb)
    )
    FROM l LEFT JOIN sec s ON true
$$;

-- 5) Turnuva → lig (turnuva sayfasındaki "Güncel: <Lig> <yıl> →" bağlantısı) ----------
CREATE OR REPLACE FUNCTION public.turnuva_ligi(p_tid bigint)
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = public
AS $$
    SELECT jsonb_build_object(
        'slug', l.slug, 'ad', l.ad,
        'yil', ls->>'yil', 'etkinlik', ls->>'etkinlik',
        'guncel', (ls->>'etkinlik') IS NOT DISTINCT FROM tr.event_name)
    FROM tournaments tr
    JOIN games g ON g.id = tr.game_id
    JOIN ligler l ON lig_eslesir(l, g.slug, tr.league_name, tr.event_name)
    CROSS JOIN LATERAL lig_sayfasi(l.slug) ls
    WHERE tr.id = p_tid
    ORDER BY l.sira
    LIMIT 1
$$;

-- 6) Lig listesi (sitemap, /tournaments şeridi, bot HTML) -----------------------------
CREATE OR REPLACE FUNCTION public.lig_listesi()
RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = public
AS $$
    SELECT COALESCE(jsonb_agg((ls - 'turnuvalar' - 'gecmis') ORDER BY l.sira, l.slug), '[]'::jsonb)
    FROM ligler l
    CROSS JOIN LATERAL lig_sayfasi(l.slug) ls
    WHERE l.aktif AND ls->>'etkinlik' IS NOT NULL
$$;

-- 7) Turnuva bir Türk ligine mi ait? PostgREST hesaplanan alanı: /tournaments listesi
-- `or=(tier.in.(S,s,A,a),turk_ligi.is.true)` ile süzer, `select=...,turk_ligi` ile okur.
CREATE OR REPLACE FUNCTION public.turk_ligi(t public.tournaments)
RETURNS boolean
LANGUAGE sql STABLE
SET search_path = public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM ligler l
        JOIN games g ON g.slug = l.oyun
        WHERE l.turk AND g.id = t.game_id
          AND (l.league_name = t.league_name OR l.ad_desen IS NOT NULL)  -- ucuz ön süzgeç: desen yalnız aday satırda
          AND lig_eslesir(l, g.slug, t.league_name, t.event_name)
    )
$$;

GRANT EXECUTE ON FUNCTION public.turk_ligi(public.tournaments) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.lig_eslesir(public.ligler, text, text, text) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.lig_sayfasi(text)  TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.turnuva_ligi(bigint) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.lig_listesi()      TO anon, authenticated;
