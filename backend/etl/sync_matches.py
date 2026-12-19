"""
Sync match data to Supabase database
"""
from database import Database
from etl.pandascore_client import PandaScoreClient
from etl.data_cleaner       import DataCleaner
from etl.adapters import MultiSourceDataAggregator, RiotAdapter, SteamAdapter
import psycopg
import json
import time
from datetime import timezone, datetime
import logging

logger = logging.getLogger(__name__)


def _extract_stream_url(streams_list):
    """PandaScore streams_list'ten varsayılan yayın. Sıra frontend `utils/yayin.js`
    `yayinlariSirala` ile aynı: dil Türkçe → İngilizce → bilinmeyen → diğer, aynı dilde
    resmi → ana. (Eskiden dile bakmadan resmi yayın seçiliyordu: Türkçe yokken Rusça açılıyordu.)"""
    adaylar = []
    for i, s in enumerate(streams_list or []):
        if not isinstance(s, dict):
            continue
        url = (s.get('raw_url') or '').strip()
        if not url.lower().startswith(('http://', 'https://')):
            continue
        dil = str(s.get('language') or '').lower().replace('_', '-').split('-')[0]
        dil_sira = 0 if dil == 'tr' else 1 if dil == 'en' else 2 if not dil else 3
        puan = dil_sira * 4 + (0 if s.get('official') else 2) + (0 if s.get('main') else 1)
        adaylar.append((puan, i, url))
    return min(adaylar)[2] if adaylar else None


class MatchSyncer:
    """Sync match data from PandaScore to Supabase"""

    def __init__(self):
        self.client  = PandaScoreClient()
        self.cleaner = DataCleaner()
        self.aggregator = MultiSourceDataAggregator([
            RiotAdapter(),
            SteamAdapter(),
        ])

    def sync_running_matches(self, game_slug, limit=50):
        """Fetch /running endpoint and upsert. Orphan resolution caller tarafından
        tüm oyunların live_id birleşimiyle ayrıca yapılır (bkz. resolve_orphans)."""
        logger.info(f"\n📡 Syncing LIVE matches for {game_slug.upper()}...")
        raw_matches = self.client.get_running_matches(game_slug, limit)

        live_ids = {m['id'] for m in (raw_matches or [])}
        fetched = len(raw_matches or [])
        cleaned_count = 0
        synced = 0

        if raw_matches:
            cleaned = self.cleaner.clean_matches(raw_matches)
            cleaned_count = len(cleaned)
            if cleaned:
                synced = self._upsert_matches(cleaned)
                logger.info(f"✅ Live sync: {synced}/{cleaned_count} upserted for {game_slug}")
        else:
            logger.info(f"   No running matches for {game_slug}")

        return {'fetched': fetched, 'cleaned': cleaned_count, 'synced': synced, 'live_ids': live_ids}

    def resolve_orphans(self, live_ids: set, cap: int = 40) -> int:
        """
        DB'de 'running' olup PandaScore /running'de artık görünmeyen maçları
        (orphan) tespit edip /matches/{id} ile final skor+status'ü günceller.

        ÖNEMLİ: Oyun-slug'ından BAĞIMSIZ çalışır — DB'deki slug'lar ('cs-go',
        'league-of-legends') ile PandaScore endpoint slug'ları ('csgo','lol')
        tutarsız olabildiği için global karşılaştırma yapılır.

        live_ids: tüm oyunların /running'inden gelen ID birleşimi (boş set =
        tüm running maçları PandaScore'a karşı yeniden doğrula). get_match_by_id
        gerçek status döndürdüğü için boş set bile güvenlidir (gerçekten canlı
        maçlar 'running' kalır).

        cap: tek çağrıda max API isteği (rate-limit koruması).
        """
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    # En eski başlamış maçlar önce (en olası bitmiş olanlar)
                    cur.execute(
                        "SELECT id FROM matches WHERE status = 'running' "
                        "ORDER BY scheduled_at ASC NULLS FIRST"
                    )
                    db_running_ids = [row[0] for row in cur.fetchall()]
        except Exception as e:
            logger.warning(f"⚠️  Could not query running matches: {e}")
            return 0

        orphaned = [mid for mid in db_running_ids if mid not in live_ids]
        if not orphaned:
            return 0

        logger.info(f"🔍 {len(orphaned)} orphan running match — fetching final status (cap={cap})...")

        resolved = []
        for match_id in orphaned[:cap]:
            raw = self.client.get_match_by_id(match_id)
            if raw and isinstance(raw, dict):
                cleaned = self.cleaner.clean_matches([raw])
                if cleaned:
                    resolved.extend(cleaned)
                # Temizlenemeyen yanıt (ör. TBD rakip) maçın bittiği anlamına gelmez → dokunma.
                continue
            durum = getattr(self.client, 'son_mac_durumu', None)
            # Yalnız gerçek 404'te zorla bitir. 429/ağ hatası "maç yok" değil: Haziran 2026'da
            # bir 429 patlamasında onlarca maç kazanansız "finished" yazıldı (10 Ara'da düzeltildi).
            # Bırakılan maç sonraki koşuda yine sorulur; pg_cron canli.durum da 4 sa sonra
            # "Ertelendi" yazıp yarım saatte bir sorar.
            if durum == 404:
                self._force_finish_match(match_id)
            elif durum == 429:
                logger.warning("⚠️  PandaScore sınırı (429) — kalan orphan maçlar sonraki koşuya")
                break

        count = self._upsert_matches(resolved) if resolved else 0
        logger.info(f"✅ Resolved {count} finished match(es) — status+score updated from PandaScore")
        return count

    def resolve_stale_upcoming(self, hours_ago: int = 6, cap: int = 40, bulk: bool = False) -> int:
        """
        scheduled_at geçmiş ama hâlâ 'not_started' olan maçları PandaScore'dan
        gerçek status'leriyle günceller (bitmiş/canceled/postponed). Turnuva
        sayfalarındaki 'oynanmamış hayalet' maçları temizler.

        get_match_by_id gerçek status döndürür — hâlâ planlıysa not_started kalır
        (güvenli), bittiyse finished+skor, iptal/ertelendiyse ilgili status.

        bulk=True: TÜM stale maçları tek geçişte (her biri bir kez) işler; aksi
        halde en eski `cap` maçı işler (cron için).
        """
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    if bulk:
                        cur.execute(
                            "SELECT id FROM matches WHERE status = 'not_started' "
                            "AND scheduled_at < NOW() - (%s * INTERVAL '1 hour') "
                            "ORDER BY scheduled_at ASC",
                            (hours_ago,),
                        )
                    else:
                        cur.execute(
                            "SELECT id FROM matches WHERE status = 'not_started' "
                            "AND scheduled_at < NOW() - (%s * INTERVAL '1 hour') "
                            "ORDER BY scheduled_at ASC LIMIT %s",
                            (hours_ago, cap),
                        )
                    ids = [r[0] for r in cur.fetchall()]
        except Exception as e:
            logger.warning(f"⚠️  Could not query stale upcoming matches: {e}")
            return 0

        if not ids:
            return 0

        logger.info(f"🔍 {len(ids)} stale not_started match — fetching real status...")
        count = 0
        # Her maç TEK kez işlenir; 40'lık batch'lerle upsert (bellek + ilerleme)
        for i in range(0, len(ids), 40):
            batch = ids[i:i + 40]
            resolved = []
            for match_id in batch:
                raw = self.client.get_match_by_id(match_id)
                if raw and isinstance(raw, dict):
                    cleaned = self.cleaner.clean_matches([raw])
                    if cleaned:
                        resolved.extend(cleaned)
            if resolved:
                count += self._upsert_matches(resolved)
        logger.info(f"✅ Resolved {count} stale not_started match(es) from PandaScore")
        return count

    def _force_finish_match(self, match_id: int):
        """PandaScore'dan alınamayan maçı 'finished' olarak işaretle (score değişmez)."""
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE matches SET status = 'finished', updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s AND status = 'running'
                        """,
                        (match_id,),
                    )
                    conn.commit()
            logger.info(f"   ⚠️  Match {match_id} force-finished (no PandaScore data available)")
        except Exception as e:
            logger.warning(f"⚠️  _force_finish_match({match_id}) error: {e}")

    def sync_game_matches(self, game_slug, limit=50, past=False, page=1, upcoming_days=7):
        """
        Sync matches for a specific game
        
        Args:
            game_slug: Game identifier (valorant, csgo, lol)
            limit: Maximum number of matches to fetch
            past: If True, fetch past matches instead of upcoming
            
        Returns:
            dict: Sync statistics
        """
        logger.info(f"\n🎮 Syncing {game_slug.upper()} {'past' if past else 'upcoming'} matches...")
        
        # Fetch matches from API
        logger.info("📥 Fetching from PandaScore API...")
        if past:
            raw_matches = self.client.get_past_matches(game_slug, limit, page)
        else:
            raw_matches = self.client.get_upcoming_matches(game_slug, limit, days_ahead=upcoming_days)
        
        if not raw_matches:
            logger.error("❌ No matches fetched from API")
            return {'fetched': 0, 'cleaned': 0, 'synced': 0}

        # Enrich PandaScore raw rows with optional Riot/Steam foundations.
        try:
            raw_matches = self.aggregator.enrich_matches(raw_matches, game_slug=game_slug)
        except Exception as agg_err:
            logger.warning(f"⚠️  Multi-source enrichment skipped due to error: {agg_err}")
        
        # Clean data
        logger.info("🧹 Cleaning data...")
        cleaned_matches = self.cleaner.clean_matches(raw_matches)
        
        if not cleaned_matches:
            logger.error("❌ No valid matches after cleaning")
            return {'fetched': len(raw_matches), 'cleaned': 0, 'synced': 0}
        
        # Sync to database
        logger.info("💾 Syncing to database...")
        synced_count = self._upsert_matches(cleaned_matches)
        
        logger.info(f"✅ Synced {synced_count} matches to database")
        
        return {
            'fetched': len(raw_matches),
            'cleaned': len(cleaned_matches),
            'synced': synced_count
        }
    
    def _upsert_matches(self, matches, lean: bool = False, kilit_deneme: int = 3):
        """
        Upsert matches to database.

        Değişiklikler:
        - scheduled_at artık timezone-aware UTC olarak kaydediliyor
        - status + winner_id her zaman güncelleniyor (stale data fix)
        - score sütunları güncelleniyor
        - raw_data her upsert'te yenileniyor (canlı veri için)
        - updated_at her zaman CURRENT_TIMESTAMP

        lean=True (geçmiş backfill): ağır raw_data JSON blob'u SAKLANMAZ (boş '{}')
        → maç başına ~1.5KB (5KB yerine). Storage tasarrufu; eski maçlar sonuç-only.

        Kilit: satırlar hep (turnuva, maç) sırasıyla yazılır (predict.py de aynı sırada),
        böylece aynı anda koşan iki iş deadlock'a girmez. Yine de deadlock kurbanı olan
        maç atlanmaz; parti commit edilince en çok `kilit_deneme` kez yeniden yazılır.
        """
        synced_count = 0
        kilitlenen = []
        matches = sorted(matches, key=lambda m: (m.get('tournament_id') or 0, m['id']))

        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                for i, match in enumerate(matches):
                    savepoint_name = f"sp_match_{i}"
                    cur.execute(f'SAVEPOINT "{savepoint_name}"')
                    try:
                        game_id = self._get_or_create_game(cur, match['game_slug'])

                        team_a_id = self._get_or_create_team(
                            cur,
                            match['team_a_id'],
                            match['team_a_name'],
                            match.get('team_a_acronym'),
                            match.get('team_a_logo'),
                            game_id,
                        )
                        team_b_id = self._get_or_create_team(
                            cur,
                            match['team_b_id'],
                            match['team_b_name'],
                            match.get('team_b_acronym'),
                            match.get('team_b_logo'),
                            game_id,
                        )

                        tournament_id = None
                        if match.get('tournament_id') and match.get('tournament_name'):
                            tournament_id = self._get_or_create_tournament(
                                cur,
                                match['tournament_id'],
                                match['tournament_name'],
                                game_id,
                                begin_at = match.get('tournament_begin_at'),
                                end_at   = match.get('tournament_end_at'),
                                tier     = match.get('tournament_tier'),
                                region   = match.get('tournament_region'),
                                league_name = match.get('league_name'),
                                event_name  = match.get('event_name'),
                            )

                        # ── Timezone-aware scheduled_at ──────────────
                        # PandaScore UTC ISO string gelir: "2025-03-15T14:00:00Z"
                        # psycopg3 datetime nesnesi kabul eder; Z suffix'ini
                        # +00:00'a dönüştürüyoruz.
                        raw_scheduled = match.get('scheduled_at', '')
                        if raw_scheduled:
                            # Z → +00:00 normalize
                            normalized = raw_scheduled.replace('Z', '+00:00')
                            try:
                                scheduled_dt = datetime.fromisoformat(normalized)
                                # tzinfo yoksa UTC varsay
                                if scheduled_dt.tzinfo is None:
                                    scheduled_dt = scheduled_dt.replace(
                                        tzinfo=timezone.utc
                                    )
                            except ValueError:
                                scheduled_dt = None
                                logger.warning(f"⚠️  Bad scheduled_at for match {match['id']}: {raw_scheduled}")
                        else:
                            scheduled_dt = None

                        # ── Upsert — tüm mutable alanlar güncelleniyor ──
                        raw = match.get('raw_data') or {}
                        number_of_games = raw.get('number_of_games')
                        if lean:
                            stream_url = None
                            stored_raw = '{}'
                        else:
                            stream_url = _extract_stream_url(raw.get('streams_list') or [])
                            stored_raw = json.dumps(raw)
                        cur.execute(
                            """
                            INSERT INTO matches (
                                id,
                                game_id,
                                team_a_id,
                                team_b_id,
                                tournament_id,
                                scheduled_at,
                                status,
                                serie_id,
                                winner_id,
                                team_a_score,
                                team_b_score,
                                round_info,
                                number_of_games,
                                stream_url,
                                raw_data,
                                updated_at
                            )
                            VALUES (
                                %s, %s, %s, %s, %s,
                                -- durum: PandaScore'da donmuş canlı maç → 'postponed'
                                -- (canli.durum, sql/canli_senkron.sql; pg_cron da onu kullanır)
                                %s, canli.durum(%s, %s::jsonb), %s, %s, %s,
                                %s, %s, %s, %s, %s,
                                CURRENT_TIMESTAMP
                            )
                            ON CONFLICT (id) DO UPDATE SET
                                status          = EXCLUDED.status,
                                winner_id       = EXCLUDED.winner_id,
                                -- ⚠️ TAKIMLAR da güncellenir (30 Eylül 2026). Eskiden
                                -- yalnız skorlar yenileniyordu; PandaScore maç bitince
                                -- opponents sırasını değiştirdiğinde (hatta bazen
                                -- rakibi düzelttiğinde) skorlar ters takıma yazılıyordu.
                                -- 427 bitmiş maçta "Paper Rex 1-2 G2, kazanan Paper Rex"
                                -- gibi kendi içinde çelişen satırlar oluşmuştu.
                                -- Takım ve skor AYNI kaynaktan, birlikte yazılır.
                                team_a_id       = COALESCE(EXCLUDED.team_a_id, matches.team_a_id),
                                team_b_id       = COALESCE(EXCLUDED.team_b_id, matches.team_b_id),
                                team_a_score    = CASE WHEN EXCLUDED.team_a_id IS NOT NULL
                                                       THEN EXCLUDED.team_a_score
                                                       ELSE matches.team_a_score END,
                                team_b_score    = CASE WHEN EXCLUDED.team_b_id IS NOT NULL
                                                       THEN EXCLUDED.team_b_score
                                                       ELSE matches.team_b_score END,
                                scheduled_at    = EXCLUDED.scheduled_at,
                                tournament_id   = COALESCE(EXCLUDED.tournament_id,
                                                           matches.tournament_id),
                                round_info      = COALESCE(EXCLUDED.round_info,
                                                           matches.round_info),
                                number_of_games = COALESCE(EXCLUDED.number_of_games,
                                                           matches.number_of_games),
                                stream_url      = COALESCE(EXCLUDED.stream_url,
                                                           matches.stream_url),
                                raw_data        = EXCLUDED.raw_data,
                                updated_at      = CURRENT_TIMESTAMP
                            """,
                            (
                                match['id'],
                                game_id,
                                team_a_id,
                                team_b_id,
                                tournament_id,
                                scheduled_dt,
                                match['status'], stored_raw,
                                match.get('serie_id'),
                                match.get('winner_id'),
                                match.get('team_a_score'),
                                match.get('team_b_score'),
                                match.get('round_info'),
                                number_of_games,
                                stream_url,
                                stored_raw,
                            ),
                        )
                        cur.execute(f'RELEASE SAVEPOINT "{savepoint_name}"')
                        synced_count += 1

                    except Exception as e:
                        if isinstance(e, psycopg.errors.DeadlockDetected) and kilit_deneme > 0:
                            kilitlenen.append(match)
                        logger.warning(f"⚠️  Error syncing match {match.get('id')}: {e}")
                        # Sadece hatalı satırı geri al, başarılı satırları koru.
                        try:
                            cur.execute(f'ROLLBACK TO SAVEPOINT "{savepoint_name}"')
                            cur.execute(f'RELEASE SAVEPOINT "{savepoint_name}"')
                        except psycopg.Error:
                            # Savepoint geri alınamazsa transaction'ı temizle.
                            conn.rollback()
                        continue

                conn.commit()

                try:
                    self._refresh_team_countries(cur)
                    conn.commit()
                except psycopg.Error as e:
                    # Ülke kodu yalnız SEO noindex kararını besliyor; maç senkronunu düşürmesin.
                    conn.rollback()
                    logger.warning(f"⚠️  Takım ülke kodu güncellenemedi: {e}")

        if kilitlenen:
            logger.warning(f"⚠️  Deadlock'a takılan {len(kilitlenen)} maç yeniden yazılıyor")
            time.sleep(1)
            synced_count += self._upsert_matches(kilitlenen, lean, kilit_deneme - 1)

        return synced_count

    def _refresh_team_countries(self, cur, days: int = 3):
        """teams.country_code'u maçların ham rakip verisinden (opponent.location) doldurur.

        Neden: botlara giden maç sayfasında C/D seviye maçlar noindex, AMA Türk takımı
        oynuyorsa dizinde kalır (kurucu kararı, 19 Eyl). PandaScore ülke bilgisini
        takım objesinde değil yalnız maçın opponents listesinde veriyor.
        Tam doldurma 19 Eyl'de bir kez yapıldı; burada yalnız son `days` günün maçları.
        """
        cur.execute(
            """
            UPDATE teams t SET country_code = x.loc
            FROM (
              SELECT DISTINCT ON (tid) tid, loc FROM (
                SELECT (o->'opponent'->>'id')::bigint AS tid,
                       o->'opponent'->>'location'   AS loc, m.scheduled_at
                FROM matches m,
                     jsonb_array_elements(COALESCE(m.raw_data->'opponents', '[]'::jsonb)) o
                WHERE m.updated_at > NOW() - make_interval(days => %s)
                  AND COALESCE(o->'opponent'->>'location', '') <> ''
              ) s ORDER BY tid, scheduled_at DESC NULLS LAST
            ) x
            WHERE t.id = x.tid AND t.country_code IS DISTINCT FROM x.loc
            """,
            (days,),
        )
        if cur.rowcount:
            logger.info(f"🌍 {cur.rowcount} takımın ülke kodu güncellendi")

    def _upsert_with_retry(self, cleaned, attempts: int = 4):
        """Lean upsert — geçici DB bağlantı düşmelerinde taze bağlantıyla retry."""
        for a in range(1, attempts + 1):
            try:
                return self._upsert_matches(cleaned, lean=True)
            except (psycopg.OperationalError, psycopg.InterfaceError) as e:
                wait = 5 * a
                logger.warning(f"⚠️  DB bağlantısı düştü (deneme {a}/{attempts}): {e}; {wait}s bekleniyor…")
                time.sleep(wait)
        logger.error("❌ Upsert kalıcı başarısız — bu batch atlandı")
        return 0

    # ── Geçmiş backfill: büyük turnuvalar (tier A/S) ──────────────────────────
    def backfill_big_tournaments(self, games, since_iso, until_iso=None,
                                 tiers='s,a', per_page=100, pace=0.3) -> dict:
        """
        Tier A/S turnuvaların FINISHED maçlarını geçmişe dönük çeker ve LEAN upsert
        eder (ağır JSON saklanmaz). Verimli akış: önce turnuvaları listele, sonra
        her turnuvanın tam maçlarını (opponents+results) çek.

        games: ['lol','csgo','valorant']; since_iso/until_iso: ISO tarih penceresi.
        Idempotent (ON CONFLICT). Rate-limit: 429'da client backoff + pace saniye.
        """
        total = {"tournaments": 0, "matches_fetched": 0, "synced": 0}
        for game in games:
            # 1) Tier A/S turnuva id'lerini topla (paginate)
            tour_ids, seen, page = [], set(), 1
            while True:
                tours = self.client.get_tournaments_by_tier(
                    game, tiers=tiers, page=page, per_page=per_page,
                    since_iso=since_iso, until_iso=until_iso,
                )
                if not tours:
                    break
                for t in tours:
                    tid = t.get("id")
                    if tid and tid not in seen:
                        seen.add(tid)
                        tour_ids.append(tid)
                if len(tours) < per_page:
                    break
                page += 1
                time.sleep(pace)
            logger.info(f"🏆 {game}: {len(tour_ids)} adet tier '{tiers}' turnuva bulundu")
            total["tournaments"] += len(tour_ids)

            # 2) Her turnuvanın maçlarını çek → clean → lean upsert
            #    Dayanıklı: bir turnuvadaki hata (API/DB kopması) tüm işi ÖLDÜRMEZ;
            #    loglanıp atlanır. Upsert geçici bağlantı düşmesinde retry'lı (idempotent).
            for idx, tid in enumerate(tour_ids, 1):
                try:
                    batch, mpage = [], 1
                    while True:
                        ms = self.client.get_matches_by_tournament(game, tid, page=mpage, per_page=per_page)
                        if not ms:
                            break
                        batch.extend(ms)
                        if len(ms) < per_page:
                            break
                        mpage += 1
                        time.sleep(pace)
                    total["matches_fetched"] += len(batch)
                    cleaned = [c for c in (DataCleaner.clean_match_data(m) for m in batch) if c]
                    if cleaned:
                        total["synced"] += self._upsert_with_retry(cleaned)
                except Exception as exc:
                    logger.warning(f"⚠️  {game} turnuva {tid} atlandı: {exc}")
                if idx % 25 == 0 or idx == len(tour_ids):
                    logger.info(f"   {game}: {idx}/{len(tour_ids)} turnuva işlendi — toplam {total['synced']} maç")
                time.sleep(pace)

        logger.info(
            f"✅ Backfill tamam — {total['tournaments']} turnuva, "
            f"{total['matches_fetched']} maç çekildi, {total['synced']} upsert (lean)"
        )
        return total

    # ── Aktif turnuvaların biten maçlarını tazele ─────────────────────────────
    def tazele_aktif_turnuvalar(self, gun: int = 3, seviyeler=('S', 'A', 'B'),
                                sinir: int = 40, pace: float = 0.3) -> dict:
        """
        Süren ya da son `gun` günde biten S/A/B turnuvalarının BİTMİŞ maçlarını
        PandaScore'dan turnuva bazında çekip upsert eder (tam veri, lean değil).

        NEDEN (2 Aralık 2026): saatlik senkron yalnız YAKLAŞAN maçları çeker; biten maç
        bir daha sorulmaz. Rakibi belli olmayan (TBD) maç temizlikte atılır, iki ETL
        koşusu arasında başlayıp biterse siteye hiç girmez; PandaScore biten maçın
        takımını sonradan düzeltirse (PGL Major Stage 2: PARIVISION → PVISION) eski
        takım kalır. 30 günde 12 S/A/B aşamasında 15 eksik maç vardı (Stage 1'de 8);
        puan tablosunda aynı takım iki satır, 3-0 takım 2-0 görünüyordu.
        Turnuva başına 1 istek; aktif S/A/B turnuva sayısı genelde < 10.

        Türk ligi ya da Türk takımı olan C/D turnuvaları da sorulur (19 Aralık 2026: TESFED
        Turkish Cup'ta FUT'un 2 maçı dahil 4 maç hiç girmemişti). Onlarda yalnız bizde
        bitmemiş ya da olmayan maç yazılır: hepsini her saat yazmak koşuyu dakikalarca uzatır.
        """
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT t.id, g.slug, upper(coalesce(t.tier, '')) = ANY(%s) AS ust_seviye
                    FROM tournaments t
                    JOIN games g ON g.id = t.game_id
                    WHERE (upper(coalesce(t.tier, '')) = ANY(%s)
                           OR public.turk_ligi(t)
                           OR EXISTS (SELECT 1 FROM matches m
                                      JOIN turk_takimlar tt ON tt.team_id IN (m.team_a_id, m.team_b_id)
                                      WHERE m.tournament_id = t.id))
                      AND t.begin_at <= now() + interval '1 day'
                      AND coalesce(t.end_at, now()) >= now() - make_interval(days => %s)
                    ORDER BY ust_seviye DESC, t.begin_at DESC
                    LIMIT %s
                    """,
                    (list(seviyeler), list(seviyeler), gun, sinir),
                )
                turnuvalar = cur.fetchall()

        sonuc = {"turnuva": len(turnuvalar), "cekilen": 0, "yazilan": 0}
        for tid, slug, ust_seviye in turnuvalar:
            try:
                batch, sayfa = [], 1
                while True:
                    ms = self.client.get_matches_by_tournament(slug, tid, page=sayfa, per_page=100)
                    if not ms:
                        break
                    batch.extend(ms)
                    if len(ms) < 100:
                        break
                    sayfa += 1
                    time.sleep(pace)
                sonuc["cekilen"] += len(batch)
                temiz = [c for c in (DataCleaner.clean_match_data(m) for m in batch) if c]
                if temiz and not ust_seviye:
                    biten = self._bitmis_olanlar([c['id'] for c in temiz])
                    temiz = [c for c in temiz if c['id'] not in biten]
                if temiz:
                    sonuc["yazilan"] += self._upsert_matches(temiz)
            except Exception as exc:
                logger.warning(f"⚠️  Turnuva {tid} tazelenemedi: {exc}")
            time.sleep(pace)

        logger.info(
            f"🏆 Aktif turnuva tazeleme — {sonuc['turnuva']} turnuva, "
            f"{sonuc['cekilen']} biten maç çekildi, {sonuc['yazilan']} upsert"
        )
        return sonuc

    @staticmethod
    def _bitmis_olanlar(idler) -> set:
        """Verilen maçlardan bizde zaten bitmiş olanlar."""
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM matches WHERE status = 'finished' AND id = ANY(%s)", (idler,))
                return {r[0] for r in cur.fetchall()}

    # PandaScore videogame.slug bazen kanonik olmayan varyant döndürür
    # ('cs-go', 'league-of-legends'). Normalize etmezsek her varyant ayrı bir
    # games satırı yaratıyordu (mükerrer id 8/9 sorunu). Tek kanonik slug'a indir.
    GAME_SLUG_ALIASES = {
        'cs-go': 'csgo', 'cs2': 'csgo', 'counter-strike': 'csgo',
        'league-of-legends': 'lol', 'leagueoflegends': 'lol',
        'dota-2': 'dota2',
    }

    def _get_or_create_game(self, cur, game_slug):
        """Get or create game in database"""
        if not game_slug:
            return None

        # Kanonik slug'a normalize et (mükerrer games kaydını önler)
        game_slug = self.GAME_SLUG_ALIASES.get(
            game_slug.strip().lower(), game_slug.strip().lower()
        )

        game_names = {
            'valorant': 'Valorant',
            'csgo': 'Counter-Strike 2',
            'lol': 'League of Legends'
        }

        cur.execute("SELECT id FROM games WHERE slug = %s", (game_slug,))
        result = cur.fetchone()
        
        if result:
            return result[0]
        
        game_name = game_names.get(game_slug, game_slug.title())
        cur.execute(
            "INSERT INTO games (slug, name) VALUES (%s, %s) ON CONFLICT (slug) DO NOTHING RETURNING id",
            (game_slug, game_name)
        )
        result = cur.fetchone()
        return result[0] if result else None
    
    def _get_or_create_team(self, cur, team_id, name, acronym=None, logo_url=None, game_id=None):
        """Get or create team in database.

        game_id: maçın oyunu. PandaScore takım kimliği oyuna özel (Eternal Fire CS2 ve
        VALORANT ayrı takım), bu yüzden maçın oyunu takımın oyunudur. Eskiden hiç
        yazılmıyordu; arama ve takım sayfası aynı adlı takımları oyunla ayırır.
        """
        cur.execute("SELECT id, game_id, name FROM teams WHERE id = %s", (team_id,))
        result = cur.fetchone()

        # teams_name_game_unique (name, game_id): aynı oyunda aynı adlı başka takım varsa
        # game_id boş kalır; yazılsaydı kısıt maçın kaydını da düşürürdü.
        if game_id is not None and (result is None or result[1] is None):
            cur.execute(
                "SELECT 1 FROM teams WHERE name = %s AND game_id = %s AND id <> %s LIMIT 1",
                (result[2] if result else name, game_id, team_id),
            )
            if cur.fetchone():
                game_id = None
        
        if result:
            if result[1] is None and game_id is not None:
                cur.execute("UPDATE teams SET game_id = %s WHERE id = %s AND game_id IS NULL", (game_id, team_id))
            return result[0]
        
        cur.execute("""
            INSERT INTO teams (id, name, acronym, logo_url, game_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                name = EXCLUDED.name,
                acronym = EXCLUDED.acronym,
                logo_url = EXCLUDED.logo_url,
                game_id = COALESCE(teams.game_id, EXCLUDED.game_id)
            RETURNING id
        """, (team_id, name, acronym, logo_url, game_id))
        
        result = cur.fetchone()
        return result[0]
    
    def _get_or_create_tournament(self, cur, tournament_id, name, game_id,
                                   begin_at=None, end_at=None,
                                   tier=None, region=None,
                                   league_name=None, event_name=None):
        """
        Get or create tournament in database.
        name = AŞAMA (Play-In/Playoffs); league_name (VCT) + event_name
        (serie full_name, "Americas Stage 2 2026") tam-ad compose'u için saklanır.
        display_name (manuel override) burada ASLA yazılmaz → korunur.
        """
        cur.execute("""
            INSERT INTO tournaments (id, name, game_id, begin_at, end_at, tier, region, league_name, event_name)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                name        = COALESCE(EXCLUDED.name, tournaments.name),
                game_id     = COALESCE(EXCLUDED.game_id, tournaments.game_id),
                begin_at    = COALESCE(EXCLUDED.begin_at, tournaments.begin_at),
                end_at      = COALESCE(EXCLUDED.end_at,   tournaments.end_at),
                tier        = COALESCE(EXCLUDED.tier,     tournaments.tier),
                region      = COALESCE(EXCLUDED.region,   tournaments.region),
                league_name = COALESCE(EXCLUDED.league_name, tournaments.league_name),
                event_name  = COALESCE(EXCLUDED.event_name,  tournaments.event_name)
            RETURNING id
        """, (tournament_id, name, game_id, begin_at, end_at, tier, region, league_name, event_name))

        result = cur.fetchone()
        return result[0] if result else None

    def mark_stale_matches_finished(self, hours_ago: int = 6) -> int:
        """
        PandaScore'dan gelmesi geciken 'running' → 'finished' geçişlerini
        düzelt: X saat önce başlamış ama hâlâ 'running' olan maçları
        'finished' olarak işaretle.

        Gerçek winner_id bilinmiyor; sadece status düzeltilir.
        Bir sonraki full sync bu maçları doğru winner ile güncelleyecek.
        """
        updated = 0
        try:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE matches
                        SET    status     = 'finished',
                               updated_at = CURRENT_TIMESTAMP
                        WHERE  status     = 'running'
                          AND  scheduled_at < NOW() - (%s * INTERVAL '1 hour')
                        RETURNING id
                        """,
                        (hours_ago,),
                    )
                    rows    = cur.fetchall()
                    updated = len(rows)
                    conn.commit()
            if updated:
                logger.info(f"🕒 Marked {updated} stale 'running' matches → 'finished'")
        except psycopg.Error as e:
            logger.warning(f"⚠️  mark_stale_matches_finished error: {e}")
        return updated