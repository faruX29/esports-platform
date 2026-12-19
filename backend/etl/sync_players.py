"""
Player & Match Stats Syncer

- Players  : /teams/{id} API endpoint üzerinden oyuncu roster'ı çeker
             (K/D/A game stats PandaScore free tier'da 403, sadece roster)
- match_stats: raw_data JSONB'den harita skoru + detayı çıkarır
               (ekstra API çağrısı gerekmez, çok hızlı)

Her iki işlem de incremental'dır:
  - Oyuncusu zaten yüklü takımlar atlanır
  - match_stats kaydı zaten olan maçlar atlanır
"""
import uuid
import json
import time
import requests
import re
import logging

from database import Database

logger = logging.getLogger(__name__)
from etl.pandascore_client import PandaScoreClient


# ── Yardımcı ──────────────────────────────────────────────────────────────────

def _player_uuid(pandascore_id: int) -> str:
    """PandaScore integer ID'den deterministik UUID üretir."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"ps-player-{pandascore_id}"))


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_nickname(name):
    raw = str(name or '').strip().lower()
    if not raw:
        return ''
    return re.sub(r'[^a-z0-9]+', '', raw)


# ── Ana Ligler ─────────────────────────────────────────────────────────────────

# https://developers.pandascore.co/reference/leagues
MAJOR_LEAGUES = {
    # ── Valorant ──────────────────────────────────────────────────────
    'valorant': [
        4663,   # VCT Americas
        4664,   # VCT EMEA
        4665,   # VCT Pacific
        4666,   # VCT CN
        4408,   # VCT Game Changers
        293,    # Valorant Champions Tour
    ],
    # ── CS2 / CSGO ────────────────────────────────────────────────────
    'csgo': [
        3,      # ESL Pro League
        4,      # BLAST Premier
        7,      # IEM (Intel Extreme Masters)
        46,     # PGL Major
        367,    # ESL Challenger
        260,    # BLAST.tv Paris Major
    ],
    # ── League of Legends ─────────────────────────────────────────────
    'lol': [
        293,    # LEC
        294,    # LCS
        295,    # LCK
        296,    # LPL
        298,    # CBLOL
        300,    # LLA
        301,    # VCS
        293,    # Worlds
    ],
}

# Oyun slug → PandaScore endpoint prefix eşlemesi
GAME_SLUGS = {
    'valorant': 'valorant',
    'csgo':     'csgo',
    'lol':      'lol',
}


class PlayerStatsSyncer:

    def __init__(self):
        self.client = PandaScoreClient()

    # ── Şema Hazırlığı ─────────────────────────────────────────────────────────

    # ensure_schema'nın eklediği her şey; buraya yazılmayan yeni kolon/indeks EKLENMEZ.
    _SEMA_KOLONLARI = {
        'players': ('pandascore_id', 'team_pandascore_id'),
        'player_match_stats': ('team_id', 'kills', 'deaths', 'assists', 'headshots',
                               'hs_percentage', 'is_win', 'stats', 'played_at',
                               'created_at', 'updated_at'),
        'teams': ('updated_at',),
    }
    _SEMA_INDEKSLERI = ('uq_players_pandascore_id', 'uq_match_stats_match_team',
                        'uq_player_match_stats_player_match', 'idx_player_match_stats_player_id')

    def _sema_eksikleri(self, cur) -> list:
        """Eksik kolon ve indeksler. Yalnız katalog okur, tablolara kilit koymaz."""
        cur.execute("""
            SELECT table_name || '.' || column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = ANY(%s)
            UNION ALL
            SELECT indexname FROM pg_indexes WHERE schemaname = 'public'
        """, (list(self._SEMA_KOLONLARI),))
        var = {r[0] for r in cur.fetchall()}
        gerekli = [f'{t}.{k}' for t, ks in self._SEMA_KOLONLARI.items() for k in ks]
        return [g for g in (*gerekli, *self._SEMA_INDEKSLERI) if g not in var]

    def ensure_schema(self):
        """
        players ve match_stats tablolarına gerekli ekstra kolonları ve
        unique index'leri ekler (IF NOT EXISTS → idempotent).

        Şema hazırsa hiçbir DDL GÖNDERMEZ (19 Aralık 2026): `ADD COLUMN IF NOT EXISTS`
        kolon varken de ACCESS EXCLUSIVE kilidi ister. Saatlik koşuda teams kilidini
        2 dk bekleyip zaman aşımına düştü; beklerken teams'i okuyan her sorgu da
        (canlı skor, site) arkasında sıraya girdi.
        """
        with Database.get_connection() as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                eksik = self._sema_eksikleri(cur)
                if not eksik:
                    logger.info("✅ Şema hazır")
                    return
                logger.warning(f"⚠️ Şemada eksik var, ekleniyor: {', '.join(eksik)}")
                cur.execute("SET lock_timeout = '5s'")   # bekleyen DDL herkesi bekletir
                # players: pandascore_id (int) + team_pandascore_id (bigint)
                cur.execute("""
                    ALTER TABLE public.players
                      ADD COLUMN IF NOT EXISTS pandascore_id      bigint,
                      ADD COLUMN IF NOT EXISTS team_pandascore_id bigint
                """)
                # pandascore_id üzerinde unique index (partial: null'ları hariç tut)
                cur.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_players_pandascore_id
                    ON public.players(pandascore_id)
                    WHERE pandascore_id IS NOT NULL
                """)
                # match_stats: (match_id, team_id) çifti unique olmalı
                cur.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_match_stats_match_team
                    ON public.match_stats(match_id, team_id)
                    WHERE match_id IS NOT NULL AND team_id IS NOT NULL
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS public.player_match_stats (
                        id            bigserial PRIMARY KEY,
                        player_id     uuid NOT NULL,
                        match_id      bigint NOT NULL,
                        team_id       bigint,
                        kills         numeric,
                        deaths        numeric,
                        assists       numeric,
                        headshots     numeric,
                        hs_percentage numeric,
                        is_win        boolean,
                        stats         jsonb DEFAULT '{}'::jsonb,
                        played_at     timestamptz,
                        created_at    timestamptz DEFAULT now(),
                        updated_at    timestamptz DEFAULT now()
                    )
                """)
                # Eski şemayla oluşmuş tablolar için eksik kolonları ekle
                # (CREATE TABLE IF NOT EXISTS mevcut tabloya kolon EKLEMEZ).
                cur.execute("""
                    ALTER TABLE public.player_match_stats
                      ADD COLUMN IF NOT EXISTS team_id       bigint,
                      ADD COLUMN IF NOT EXISTS kills         numeric,
                      ADD COLUMN IF NOT EXISTS deaths        numeric,
                      ADD COLUMN IF NOT EXISTS assists       numeric,
                      ADD COLUMN IF NOT EXISTS headshots     numeric,
                      ADD COLUMN IF NOT EXISTS hs_percentage numeric,
                      ADD COLUMN IF NOT EXISTS is_win        boolean,
                      ADD COLUMN IF NOT EXISTS stats         jsonb DEFAULT '{}'::jsonb,
                      ADD COLUMN IF NOT EXISTS played_at     timestamptz,
                      ADD COLUMN IF NOT EXISTS created_at    timestamptz DEFAULT now(),
                      ADD COLUMN IF NOT EXISTS updated_at    timestamptz DEFAULT now()
                """)
                cur.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_player_match_stats_player_match
                    ON public.player_match_stats(player_id, match_id)
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_player_match_stats_player_id
                    ON public.player_match_stats(player_id)
                """)
                # teams: roster senkronizasyon takibi için updated_at
                cur.execute("""
                    ALTER TABLE public.teams
                      ADD COLUMN IF NOT EXISTS updated_at timestamptz DEFAULT now()
                """)
                cur.execute("RESET lock_timeout")
        logger.info("✅ Şema hazır")

    # ── Oyuncular ──────────────────────────────────────────────────────────────

    def sync_team_players(self, limit=50):
        """
        DB'deki takımlar için PandaScore /teams/{id} endpoint'ini çağırır.
        Her çalışmada tüm takımların rosterını replace eder — transfer sonrası
        eski oyuncular takımdan otomatik temizlenir.

        Strateji:
          1. Takımın mevcut oyuncularının team_pandascore_id'sini NULL yap
          2. API'dan gelen güncel roster'ı upsert et
          Bu sayede transfer olan oyuncular artık eski takımda görünmez.

        Args:
            limit: Bir seferde işlenecek max takım sayısı (en eski sync'lenenler önce)
        """
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                # En uzun süredir güncellenmemiş takımları önce işle
                cur.execute("""
                    SELECT id, name
                    FROM teams
                    ORDER BY updated_at ASC NULLS FIRST
                    LIMIT %s
                """, (limit,))
                teams = cur.fetchall()

        if not teams:
            logger.info("✅ Senkronize edilecek takım bulunamadı.")
            return 0

        logger.info(f"👤 {len(teams)} takım için roster güncelleniyor...")
        total_players = 0
        empty_teams   = 0

        for team_id, team_name in teams:
            try:
                url  = f"{self.client.base_url}/teams/{team_id}"
                resp = requests.get(
                    url,
                    params={'token': self.client.api_token},
                    timeout=15
                )

                if resp.status_code == 404:
                    empty_teams += 1
                    continue
                if resp.status_code != 200:
                    logger.warning(f"  ⚠️  {team_name}: API {resp.status_code}")
                    continue

                api_players = resp.json().get('players', [])

                with Database.get_connection() as conn:
                    with conn.cursor() as cur:
                        # Adım 1: Bu takımın tüm mevcut oyuncularını serbest bırak
                        # (transfer etmiş oyuncular artık bu takımda görünmez)
                        cur.execute("""
                            UPDATE players
                            SET team_pandascore_id = NULL
                            WHERE team_pandascore_id = %s
                        """, (team_id,))

                        if not api_players:
                            empty_teams += 1
                            conn.commit()
                            continue

                        # Adım 2: Güncel roster'ı upsert et
                        for p in api_players:
                            parts     = [p.get('first_name', ''), p.get('last_name', '')]
                            real_name = ' '.join(x for x in parts if x).strip() or None

                            cur.execute("""
                                INSERT INTO players
                                  (id, nickname, real_name, role, image_url,
                                   pandascore_id, team_pandascore_id, nationality)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                ON CONFLICT (pandascore_id)
                                  WHERE pandascore_id IS NOT NULL
                                DO UPDATE SET
                                  nickname           = EXCLUDED.nickname,
                                  real_name          = EXCLUDED.real_name,
                                  role               = EXCLUDED.role,
                                  image_url          = EXCLUDED.image_url,
                                  team_pandascore_id = EXCLUDED.team_pandascore_id,
                                  nationality        = COALESCE(EXCLUDED.nationality, players.nationality)
                            """, (
                                _player_uuid(p['id']),
                                p.get('name', 'Unknown'),
                                real_name,
                                p.get('role'),
                                p.get('image_url'),
                                p['id'],
                                team_id,
                                p.get('nationality'),
                            ))

                        # Adım 3: Takımın updated_at'ini güncelle (sıra takibi için)
                        cur.execute("""
                            UPDATE teams SET updated_at = now() WHERE id = %s
                        """, (team_id,))

                    conn.commit()

                total_players += len(api_players)
                logger.info(f"  ✅ {team_name}: {len(api_players)} oyuncu")
                time.sleep(0.15)  # Rate-limit koruması

            except Exception as e:
                logger.warning(f"  ⚠️  {team_name}: {e}")
                continue

        logger.info(f"\n📊 Sonuç: {total_players} oyuncu güncellendi"
              f" | {empty_teams} boş/silinmiş takım atlandı")
        return total_players

    # ── Maç İstatistikleri ────────────────────────────────────────────────────

    def sync_match_stats(self, limit=500, batch_size=100, tazele_gun=14):
        """
        raw_data JSONB'den takım bazlı maç istatistiklerini çıkarır.
        Ekstra API çağrısı yoktur — tüm veri zaten DB'de.
        Incremental: match_stats kaydı zaten olan maçları atlar.

        Optimizasyon: tek DB bağlantısı + executemany batch insert
        (döngü başına ayrı connection yerine → 50-100x daha hızlı)

        Args:
            limit:      Bir seferde işlenecek max maç sayısı
            batch_size: Kaç satırda bir commit yapılacağı
            tazele_gun: Canlıyken yazılıp bayat kalan satırı kaç gün geriye kadar tazele;
                        None = tüm geçmiş (tek seferlik doldurma, sorgu ~6 sn)

        Returns:
            int: İşlenen maç sayısı
        """
        INSERT_SQL = """
            INSERT INTO match_stats (match_id, team_id, stats)
            VALUES (%s, %s, %s)
            ON CONFLICT (match_id, team_id)
              WHERE match_id IS NOT NULL AND team_id IS NOT NULL
            DO UPDATE SET stats = EXCLUDED.stats
        """

        # Maçın takımı sonradan değişince (TBD → gerçek takım, kadro düzeltmesi) eski takımın satırı
        # kalıyordu → o takımın analitiğine oynamadığı maç giriyordu (4 Kas: 216 satır silindi).
        DELETE_YETIM_SQL = """
            DELETE FROM match_stats
            WHERE match_id = %s AND team_id IS NOT NULL AND team_id <> ALL(%s::bigint[])
        """

        INSERT_PLAYER_STATS_SQL = """
            INSERT INTO player_match_stats (
                player_id,
                match_id,
                team_id,
                kills,
                deaths,
                assists,
                headshots,
                hs_percentage,
                is_win,
                stats,
                played_at,
                updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (player_id, match_id)
            DO UPDATE SET
                team_id       = EXCLUDED.team_id,
                kills         = EXCLUDED.kills,
                deaths        = EXCLUDED.deaths,
                assists       = EXCLUDED.assists,
                headshots     = EXCLUDED.headshots,
                hs_percentage = EXCLUDED.hs_percentage,
                is_win        = EXCLUDED.is_win,
                stats         = EXCLUDED.stats,
                played_at     = COALESCE(EXCLUDED.played_at, player_match_stats.played_at),
                updated_at    = now()
        """

        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                # 1) İşlenecek maçları çek — finished + running (canlı maçları da dahil et)
                cur.execute("""
                    SELECT m.id, m.team_a_id, m.team_b_id, m.winner_id, m.scheduled_at, m.raw_data
                    FROM matches m
                    WHERE m.status IN ('finished', 'running')
                      AND m.raw_data IS NOT NULL
                      AND (
                          m.status = 'running'   -- canlı maçları her zaman yenile
                          OR NOT EXISTS (
                              SELECT 1 FROM match_stats ms
                              WHERE ms.match_id = m.id
                          )
                          -- Canlıyken yazılıp maç bitince hiç tazelenmeyen satır: oyun hâlâ
                          -- "running", kazananı boş. raw_data'da da running ise (API henüz
                          -- güncellemedi) her koşuda boşuna işlenmesin diye atla. 14 gün sınırı
                          -- sorguyu ~0,3 sn'de tutar (sınırsız tüm geçmişi tarar, ~6 sn).
                          OR (
                              m.status = 'finished'
                              AND NOT (m.raw_data @? '$.games[*] ? (@.status == "running")')
                              AND (%s::int IS NULL OR m.scheduled_at > now() - make_interval(days => %s::int))
                              AND EXISTS (
                                  SELECT 1 FROM match_stats ms
                                  WHERE ms.match_id = m.id
                                    AND ms.stats @? '$.games_detail[*] ? (@.status == "running")'
                              )
                          )
                      )
                    ORDER BY m.status DESC, m.id DESC
                    LIMIT %s
                """, (tazele_gun, tazele_gun, limit))
                matches = cur.fetchall()

                if not matches:
                    logger.info("✅ Tüm maç istatistikleri zaten yüklü.")
                    return 0

                logger.info(f"📊 {len(matches)} maç için istatistik işleniyor...")
                processed = 0
                skipped   = 0
                batch     = []   # (match_id, team_id, stats_json)
                yetim_batch = []  # (match_id, [geçerli team_id'ler])
                player_batch = []

                cur.execute("SELECT id, pandascore_id, nickname FROM players")
                player_rows = cur.fetchall()
                players_by_psid = {}
                players_by_name = {}
                for p_id, pandascore_id, nickname in player_rows:
                    if pandascore_id is not None:
                        players_by_psid[int(pandascore_id)] = p_id
                    normalized_name = _normalize_nickname(nickname)
                    if normalized_name and normalized_name not in players_by_name:
                        players_by_name[normalized_name] = p_id

                # 2) Python'da parse et, batch biriktir
                for match_id, team_a_id, team_b_id, winner_id, scheduled_at, raw_data in matches:
                    try:
                        results = raw_data.get('results', [])
                        games   = raw_data.get('games',   [])

                        if not (team_a_id or team_b_id):
                            skipped += 1
                            continue

                        score_map = {
                            r['team_id']: r['score']
                            for r in (results or [])
                            if r.get('team_id') is not None
                        }

                        games_detail = []
                        for g in (games or []):
                            # Harita başına oyuncu KDA'ları
                            game_players = []
                            for team_entry in (g.get('teams') or []):
                                t_obj = team_entry.get('team') or {}
                                t_id  = t_obj.get('id')
                                t_score = team_entry.get('score')
                                for p_entry in (team_entry.get('players') or []):
                                    p_obj = p_entry.get('player') or {}
                                    game_players.append({
                                        'player_id':   p_obj.get('id'),
                                        'player_name': p_obj.get('name') or p_obj.get('nickname'),
                                        'team_id':     t_id,
                                        'kills':       p_entry.get('kills'),
                                        'deaths':      p_entry.get('deaths'),
                                        'assists':     p_entry.get('assists'),
                                        'headshots':   p_entry.get('headshots'),
                                        'team_score':  t_score,
                                    })

                            # Harita başına takım skorları {team_id: score}
                            game_team_scores = {
                                (te.get('team') or {}).get('id'): te.get('score')
                                for te in (g.get('teams') or [])
                                if (te.get('team') or {}).get('id') is not None
                            }

                            games_detail.append({
                                'position':       g.get('position'),
                                'map_name':       (g.get('map') or {}).get('name'),
                                'winner_id':      (g.get('winner') or {}).get('id'),
                                'length_seconds': g.get('length'),
                                'status':         g.get('status'),
                                'team_scores':    game_team_scores,
                                'players':        game_players,
                            })

                        for tid in [team_a_id, team_b_id]:
                            if not tid:
                                continue
                            batch.append((
                                match_id,
                                tid,
                                json.dumps({
                                    'score':        score_map.get(tid),
                                    'games_detail': games_detail,
                                })
                            ))
                        yetim_batch.append((match_id, [t for t in (team_a_id, team_b_id) if t]))

                        player_rows_for_match = self._extract_player_stat_rows(raw_data)
                        for stat_row in player_rows_for_match:
                            player_uuid = None
                            player_psid = stat_row.get('player_id')
                            if player_psid is not None:
                                try:
                                    player_uuid = players_by_psid.get(int(player_psid))
                                except (TypeError, ValueError):
                                    player_uuid = None

                            if not player_uuid:
                                normalized_name = _normalize_nickname(stat_row.get('player_name'))
                                if normalized_name:
                                    player_uuid = players_by_name.get(normalized_name)

                            if not player_uuid:
                                continue

                            kills = _to_float(stat_row.get('kills'))
                            deaths = _to_float(stat_row.get('deaths'))
                            assists = _to_float(stat_row.get('assists'))
                            headshots = _to_float(stat_row.get('headshots'))
                            hs_pct = _to_float(stat_row.get('hs_pct') or stat_row.get('hs_percentage'))

                            if hs_pct is None and kills and headshots is not None and kills > 0:
                                hs_pct = (headshots / kills) * 100

                            row_team_id = stat_row.get('team_id')
                            if row_team_id is not None:
                                try:
                                    row_team_id = int(row_team_id)
                                except (TypeError, ValueError):
                                    row_team_id = None

                            is_win = None
                            if winner_id is not None and row_team_id is not None:
                                is_win = int(winner_id) == int(row_team_id)

                            payload_stats = {
                                'source': stat_row.get('source') or 'raw_data',
                                'kda': _to_float(stat_row.get('kda')),
                                'win_rate': _to_float(stat_row.get('win_rate')),
                                'samples': stat_row.get('samples'),
                            }

                            player_batch.append((
                                player_uuid,
                                match_id,
                                row_team_id,
                                kills,
                                deaths,
                                assists,
                                headshots,
                                hs_pct,
                                is_win,
                                json.dumps(payload_stats),
                                scheduled_at,
                            ))

                        processed += 1

                        # 3) batch_size dolunca flush et
                        if len(batch) >= batch_size:
                            cur.executemany(INSERT_SQL, batch)
                            cur.executemany(DELETE_YETIM_SQL, yetim_batch)
                            if player_batch:
                                cur.executemany(INSERT_PLAYER_STATS_SQL, player_batch)
                            conn.commit()
                            batch.clear()
                            yetim_batch.clear()
                            player_batch.clear()

                    except Exception as e:
                        logger.warning(f"  ⚠️  match {match_id}: {e}")
                        continue

                # 4) Kalan satırları yaz
                if batch:
                    cur.executemany(INSERT_SQL, batch)
                    cur.executemany(DELETE_YETIM_SQL, yetim_batch)
                if player_batch:
                    cur.executemany(INSERT_PLAYER_STATS_SQL, player_batch)
                if batch or player_batch:
                    conn.commit()

        logger.info(f"\n📊 Sonuç: {processed} maç işlendi | {skipped} atlandı")
        return processed

    def _extract_player_stat_rows(self, raw_data):
        """Raw match payload içindeki player-level metrik satırlarını normalize eder."""
        source_enrichment = raw_data.get('source_enrichment') if isinstance(raw_data, dict) else {}
        rows = []

        if isinstance(source_enrichment, dict):
            for source_name, source_payload in source_enrichment.items():
                if not isinstance(source_payload, dict):
                    continue

                history = source_payload.get('match_history')
                if isinstance(history, list):
                    rows.extend(self._normalize_player_rows(history, source_name))

                detail = source_payload.get('match_detail')
                if isinstance(detail, dict):
                    detail_rows = detail.get('player_metrics')
                    if isinstance(detail_rows, list):
                        rows.extend(self._normalize_player_rows(detail_rows, source_name))

                direct_rows = source_payload.get('player_metrics')
                if isinstance(direct_rows, list):
                    rows.extend(self._normalize_player_rows(direct_rows, source_name))

        pandascore_rows = raw_data.get('pandascore_player_summaries') if isinstance(raw_data, dict) else None
        if isinstance(pandascore_rows, list):
            rows.extend(self._normalize_player_rows(pandascore_rows, 'pandascore'))

        return rows

    def _normalize_player_rows(self, items, source):
        normalized = []
        for item in items:
            if not isinstance(item, dict):
                continue

            player_obj = item.get('player') if isinstance(item.get('player'), dict) else {}
            normalized.append({
                'player_id': item.get('player_id') or item.get('id') or item.get('pandascore_id') or player_obj.get('id'),
                'player_name': item.get('player_name') or item.get('name') or item.get('nickname') or player_obj.get('name') or player_obj.get('nickname'),
                'team_id': item.get('team_id') or (item.get('team') or {}).get('id') if isinstance(item.get('team'), dict) else item.get('team_id'),
                'kills': item.get('kills') or item.get('total_kills') or item.get('frags'),
                'deaths': item.get('deaths') or item.get('total_deaths'),
                'assists': item.get('assists') or item.get('total_assists'),
                'headshots': item.get('headshots') or item.get('headshot_kills') or item.get('hs_kills'),
                'kda': item.get('kda'),
                'hs_pct': item.get('hs_pct') or item.get('hs_percentage') or item.get('headshot_percentage'),
                'win_rate': item.get('win_rate') or item.get('wr'),
                'samples': item.get('samples'),
                'source': source,
            })
        return normalized

    # ── Aktif Kadro Sync ───────────────────────────────────────────────────────

    def sync_all_active_rosters(self, days=90, batch_size=50, force=False):
        """
        Son `days` gün içinde maçı olan tüm takımların kadrolarını PandaScore'dan çeker.
        
        - force=False (varsayılan): oyuncusu zaten yüklü takımları atlar
        - force=True              : tüm takımları yeniden çeker (güncellik için)

        NOT: Aralık ifadesi `make_interval(days => %s)` ile kurulur.
        `INTERVAL '%s days'` YAZILMAZ — `%s` tırnak içinde kaldığı için
        parametre yerine geçmez ve `days` argümanı sessizce yok sayılır
        (2026-08-25'te bu yüzden 7/30/90 hepsi aynı takım kümesini dönüyordu).

        Args:
            days:       Kaç günlük geçmişe bakılacağı
            batch_size: Kaç takım sonra kısa bekleme yapılacağı (rate-limit)
            force:      True ise zaten yüklü kadroları da yenile

        Returns:
            dict: { teams_processed, players_upserted, teams_skipped, errors }
        """
        self.ensure_schema()

        # 1) Aktif takımları bul
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                if force:
                    cur.execute("""
                        SELECT DISTINCT t.id, t.name
                        FROM teams t
                        JOIN matches m
                          ON m.team_a_id = t.id OR m.team_b_id = t.id
                        WHERE m.scheduled_at >= NOW() - make_interval(days => %s)
                        ORDER BY t.id
                    """, (days,))
                else:
                    cur.execute("""
                        SELECT DISTINCT t.id, t.name
                        FROM teams t
                        JOIN matches m
                          ON m.team_a_id = t.id OR m.team_b_id = t.id
                        WHERE m.scheduled_at >= NOW() - make_interval(days => %s)
                          AND NOT EXISTS (
                              SELECT 1 FROM players p
                              WHERE p.team_pandascore_id = t.id
                          )
                        ORDER BY t.id
                    """, (days,))
                teams = cur.fetchall()

        if not teams:
            logger.info("✅ Tüm aktif takım kadroları zaten yüklü.")
            return {'teams_processed': 0, 'players_upserted': 0,
                    'teams_skipped': 0, 'errors': 0}

        logger.info(f"👤 {len(teams)} aktif takım için kadro çekiliyor "
              f"(son {days} gün, force={force})...")

        teams_processed = 0
        players_upserted = 0
        players_flushed = 0
        teams_skipped = 0
        errors = 0

        with Database.get_connection() as conn:
            for idx, (team_id, team_name) in enumerate(teams, 1):
                result = self._fetch_and_upsert_team_players(team_id, team_name, conn)

                if result is None:
                    errors += 1
                elif result['upserted'] > 0:
                    players_upserted += result['upserted']
                    players_flushed  += result['flushed']
                    teams_processed  += 1
                    flush_note = f", {result['flushed']} serbest" if result['flushed'] > 0 else ""
                    logger.info(f"  [{idx}/{len(teams)}] ✅ {team_name}: "
                          f"{result['upserted']} oyuncu{flush_note}")

                # Rate-limit koruması: her batch_size takımda bir kısa bekleme
                if idx % batch_size == 0:
                    logger.info(f"  ⏸  {batch_size} takım işlendi, 2s bekleniyor...")
                    time.sleep(2)
                else:
                    time.sleep(0.15)

        logger.info(f"\n📊 Kadro sync sonucu:")
        logger.info(f"   Takım işlendi  : {teams_processed}")
        logger.info(f"   Oyuncu upsert  : {players_upserted}")
        logger.info(f"   Serbest bırak  : {players_flushed}")
        logger.info(f"   Atlanan takım  : {teams_skipped}")
        logger.info(f"   Hata           : {errors}")
        return {
            'teams_processed': teams_processed,
            'players_upserted': players_upserted,
            'players_flushed': players_flushed,
            'teams_skipped': teams_skipped,
            'errors': errors,
        }

    # ── Ortak Yardımcı: Tek Takım İçin Oyuncu Çek+Upsert ──────────────────────

    def _fetch_and_upsert_team_players(self, team_id, team_name, conn):
        """
        PandaScore /teams/{team_id} kadrosunu çekip players tablosuna yazar.
        (Eski davranış korunur; çekme ve yazma 21 Eyl'de ikiye bölündü ki
        sync_notable_rosters önce TÜM kadroları toplayıp sonra yazabilsin.)

        Returns: {'upserted', 'flushed'} | None (hata)
        """
        api_players = self._fetch_team_roster(team_id, team_name)
        if api_players is None:
            return None
        if not api_players:
            return {'upserted': 0, 'flushed': 0}   # Boş kadro (bant dışı takım vb.)
        return self._upsert_team_roster(team_id, team_name, api_players, conn)

    def _fetch_team_roster(self, team_id, team_name):
        """
        PandaScore /teams/{team_id} → oyuncu listesi.
        Exponential backoff: 429 → 10s, 20s, 40s (max 3 deneme).

        Returns: list (boş olabilir) | None (404 / hata / denemeler tükendi)
        """
        url = f"{self.client.base_url}/teams/{team_id}"
        max_retries = 3

        for attempt in range(max_retries):
            try:
                resp = requests.get(
                    url,
                    params={'token': self.client.api_token},
                    timeout=20,
                )
            except requests.exceptions.RequestException as exc:
                logger.warning(f"    ⚠️  {team_name} (attempt {attempt+1}): {exc}")
                time.sleep(5 * (attempt + 1))
                continue

            if resp.status_code == 404:
                return None        # Takım artık mevcut değil

            if resp.status_code == 429:
                wait = 10 * (2 ** attempt)   # 10s → 20s → 40s
                logger.info(f"    ⏳ Rate-limit — {wait}s bekleniyor "
                      f"(attempt {attempt+1}/{max_retries})...")
                time.sleep(wait)
                continue           # Tekrar dene

            if resp.status_code == 503:        # PandaScore bazen geçici kapanır
                wait = 15 * (attempt + 1)
                logger.warning(f"    ⚠️  503 Service Unavailable — {wait}s bekleniyor...")
                time.sleep(wait)
                continue

            if resp.status_code != 200:
                logger.warning(f"    ⚠️  {team_name}: API {resp.status_code}")
                return None

            return resp.json().get('players', []) or []

        logger.error(f"    ❌ {team_name}: {max_retries} denemede başarılı olunamadı")
        return None

    def _upsert_team_roster(self, team_id, team_name, api_players, conn, transfer=None):
        """
        Oyuncuları upsert eder, kadroda olmayanları serbest bırakır (NULL).

        transfer: None → transfer kaydı yok (eski davranış).
                  dict → PandaScore kadro farkından roster_changes kaydı yazılır:
                    {'coklu': set(pandascore_id)  — bu koşuda birden çok takımda
                                                    görünen oyuncular (kayıt YOK),
                     'oyun': 'valorant' | ...,
                     'bugun': date,
                     'turk': set(team_id)        — turk_takimlar,
                     'gorulen': set(pandascore_id) — bu koşuda herhangi bir
                                                    kadroda görünen oyuncular}
                  Türk takımında (turk_takimlar) iki hareket daha yazılır: önceki takımı
                  bilinmeyen oyuncunun KATILMASI ve kadrodan düşüp bu koşuda başka
                  kadroda görünmeyen oyuncunun AYRILMASI (yeni takımı bilinmez).
                  Yabancı takımda ikisi de gürültü olduğu için yazılmaz.
        Returns: {'upserted', 'flushed', 'transfers'}
        """
        api_ps_ids = [p['id'] for p in api_players]
        transfers = 0
        turk = transfer is not None and team_id in transfer.get('turk', ())

        with conn.cursor() as cur:
            onceki = {}
            kadro_vardi = False
            if turk:
                # Kadrosu ilk kez yüklenen takımda herkes "yeni"dir → katılım yazılmaz.
                cur.execute("SELECT count(*) FROM players WHERE team_pandascore_id = %s", (team_id,))
                kadro_vardi = cur.fetchone()[0] >= 2
            if transfer is not None:
                # Upsert'ten ÖNCE eski takımı oku. Kadrodan düşmüş (NULL) oyuncu için
                # son takım extra_metadata.son_takim'de saklanır (aşağıdaki flush).
                cur.execute("""
                    SELECT pandascore_id, id,
                           COALESCE(team_pandascore_id,
                                    NULLIF(extra_metadata->>'son_takim', '')::bigint)
                    FROM players
                    WHERE pandascore_id = ANY(%s::bigint[])
                """, (api_ps_ids,))
                onceki = {r[0]: (r[1], r[2]) for r in cur.fetchall()}

            for p in api_players:
                parts     = [p.get('first_name', ''), p.get('last_name', '')]
                real_name = ' '.join(x for x in parts if x).strip() or None

                cur.execute("""
                    INSERT INTO players
                      (id, nickname, real_name, role, image_url,
                       pandascore_id, team_pandascore_id, nationality)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (pandascore_id)
                      WHERE pandascore_id IS NOT NULL
                    DO UPDATE SET
                      nickname           = EXCLUDED.nickname,
                      real_name          = EXCLUDED.real_name,
                      role               = EXCLUDED.role,
                      image_url          = EXCLUDED.image_url,
                      team_pandascore_id = EXCLUDED.team_pandascore_id,
                      nationality        = COALESCE(EXCLUDED.nationality, players.nationality)
                """, (
                    _player_uuid(p['id']),
                    p.get('name') or 'Unknown',
                    real_name,
                    p.get('role'),
                    p.get('image_url'),   # ← mutlaka çekiliyor
                    p['id'],
                    team_id,
                    # ISO-3166 alpha-2 ("TR"). 24 Eki'ye kadar yazılmıyordu → sütun boştu;
                    # Türk kadrolu yabancı takımları (turk_takimlar görünümü) bu bulur.
                    p.get('nationality'),
                ))

                if transfer is None or p['id'] in transfer['coklu']:
                    continue
                player_uuid, eski_takim = onceki.get(p['id'], (None, None))
                if eski_takim == team_id:
                    continue   # takımı değişmemiş
                if not eski_takim:
                    # Yeni ya da serbest oyuncu: yalnız Türk takımına katılırsa haber
                    if turk and kadro_vardi:
                        transfers += self._transfer_yaz(
                            cur, player_uuid or _player_uuid(p['id']), p, None, team_id,
                            team_name, transfer)
                    continue
                transfers += self._transfer_yaz(
                    cur, player_uuid, p, eski_takim, team_id, team_name, transfer)

            # ── Roster Flush ──────────────────────────────────────────────
            # Bu takımda kayıtlı ama güncel API kadrosunda olmayan oyuncuların
            # team_pandascore_id'sini NULL'a çek (serbest oyuncu). Son takım
            # extra_metadata.son_takim'e yazılır: oyuncu günler sonra başka bir
            # takımda belirirse transferin KAYNAĞI kaybolmasın (21 Eyl).
            # psycopg3'te list → bigint[] array olarak geçirilir; != ALL(...) kullanılır.
            cur.execute("""
                UPDATE players
                SET team_pandascore_id = NULL,
                    extra_metadata = COALESCE(extra_metadata, '{}'::jsonb)
                                     || jsonb_build_object('son_takim', %s::bigint)
                WHERE team_pandascore_id = %s
                  AND pandascore_id IS NOT NULL
                  AND pandascore_id != ALL(%s::bigint[])
                RETURNING id, pandascore_id, nickname, role
            """, (team_id, team_id, api_ps_ids))
            dusenler = cur.fetchall()
            flushed = len(dusenler)

            # Türk takımından ayrılış: bu koşuda başka kadroda görünen oyuncu için
            # yazılmaz (yeni takımına geçişi transfer olarak zaten yazılır/yazılacak).
            # PandaScore gecikmesiyle düşüp geri gelen oyuncu haber olmasın diye
            # haber üretimi bu kaydı bekletir (news_generator._fetch_pending_transfers).
            if turk:
                for uid, pid, ad, rol in dusenler:
                    if pid in transfer['coklu'] or pid in transfer.get('gorulen', ()):
                        continue
                    transfers += self._transfer_yaz(
                        cur, uid, {'id': pid, 'name': ad, 'role': rol}, team_id, None,
                        None, transfer)

        conn.commit()

        if flushed > 0:
            logger.info(f"    🔄 {team_name}: {flushed} eski oyuncu serbest bırakıldı (kadro dışı)")

        return {'upserted': len(api_players), 'flushed': flushed, 'transfers': transfers}

    def _transfer_yaz(self, cur, player_uuid, p, eski_takim, yeni_takim, yeni_ad, transfer):
        """PandaScore kadro farkından tek roster_changes kaydı. Aynı gün tekrarı yazmaz.

        eski_takim None → katılım (önceki takım bilinmiyor); yeni_takim None → ayrılış.
        """
        eski_ad = None
        if eski_takim:
            cur.execute("SELECT name FROM teams WHERE id = %s", (eski_takim,))
            r = cur.fetchone()
            eski_ad = r[0] if r else None
        bugun = transfer['bugun']
        payload = {
            'old_team': eski_ad, 'new_team': yeni_ad, 'player': p.get('name'),
            'role': p.get('role'), 'game': transfer.get('oyun'),
            'kaynak': 'pandascore_kadro_farki',
        }
        cur.execute("""
            INSERT INTO roster_changes
              (player_id, source_team_id, target_team_id, transfer_date,
               transfer_type, data_source, raw_payload, idempotency_hash)
            VALUES (%s, %s, %s, %s, %s, 'pandascore_roster', %s::jsonb,
                    md5(%s))
            ON CONFLICT (idempotency_hash) DO NOTHING
        """, (
            player_uuid, eski_takim, yeni_takim, bugun,
            'release' if yeni_takim is None else 'permanent', json.dumps(payload),
            f"ps-roster:{p['id']}:{eski_takim or '-'}:{yeni_takim or '-'}:{bugun.isoformat()}",
        ))
        if cur.rowcount:
            logger.info(f"    🔁 Transfer: {p.get('name')}  {eski_ad or eski_takim or '?'} → "
                        f"{yeni_ad or 'kadro dışı'}")
        return cur.rowcount

    def sync_notable_rosters(self, days=60, kaydet=True, pace=0.4, sadece_turk=False):
        """
        Önemli takımların kadrolarını PandaScore'dan günceller ve kadro FARKINDAN
        transfer kaydı üretir (Liquipedia 21 Eyl'de kapandı; transferin yeni kaynağı).

        Kapsam: son `days` günde S/A/B seviyesinde maçı olan takımlar + Türk takımları
        (turk_takimlar). ~234 takım → günde ~234 istek (ücretsiz sınır 1000/saat).

        sadece_turk=True → yalnız son `days` günde maçı olan Türk takımları (~30 istek).
        Kadro işinin her koşusunda çalışır: Türk takımı haberi günlük işi beklemesin.

        kaydet=False → TABAN ÇİZGİSİ: kadrolar güncellenir, transfer yazılmaz. İlk
        koşu böyle yapılmalı: mevcut kadrolar Liquipedia'dan geldiği için PandaScore
        ile farklar transfer DEĞİL, iki kaynağın uyuşmazlığıdır → sahte haber seli.

        İki aşamalı: önce TÜM kadrolar çekilir, sonra yazılır. Aynı oyuncu bu koşuda
        birden çok takımda görünüyorsa (ana takım + akademi gibi) transfer yazılmaz;
        yoksa her gün iki takım arasında gidip gelen sahte transferler oluşurdu.
        """
        from datetime import date
        from collections import Counter

        self.ensure_schema()
        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT team_id FROM turk_takimlar")
                turk = {r[0] for r in cur.fetchall()}
                cur.execute("""
                    SELECT DISTINCT t.id, t.name, g.slug
                    FROM teams t
                    JOIN matches m ON m.team_a_id = t.id OR m.team_b_id = t.id
                    LEFT JOIN tournaments tn ON tn.id = m.tournament_id
                    LEFT JOIN games g ON g.id = t.game_id
                    WHERE m.scheduled_at >= NOW() - make_interval(days => %s)
                      AND (t.id = ANY(%s::bigint[])
                           OR (NOT %s AND UPPER(LEFT(COALESCE(tn.tier, ''), 1)) IN ('S', 'A', 'B')))
                    ORDER BY t.id
                """, (days, list(turk), sadece_turk))
                takimlar = cur.fetchall()

        logger.info(f"👥 {len(takimlar)} {'Türk ' if sadece_turk else ''}takımın kadrosu çekiliyor "
                    f"(son {days} gün, "
                    f"{'transfer kaydıyla' if kaydet else 'TABAN ÇİZGİSİ, transfer yazılmaz'})")

        kadrolar, hata = {}, 0
        for tid, ad, oyun in takimlar:
            oyuncular = self._fetch_team_roster(tid, ad)
            if oyuncular is None:
                hata += 1
            elif oyuncular:
                kadrolar[tid] = (ad, oyun, oyuncular)
            time.sleep(pace)

        sayac = Counter(p['id'] for _, _, oy in kadrolar.values() for p in oy)
        gorulen = set(sayac)

        # Eski takımı bu koşuda çekilmeyen oyuncu: eski takımın kadrosuna da bak. Hâlâ
        # oradaysa (ana takım + akademi, stand-in) transfer değil, iki kadroda birden.
        # Türk modunda bu bakış şart: yabancı takımlar çekilmediği için oyuncu her
        # koşuda iki takım arasında gidip gelen sahte transfer üretirdi. Aday az
        # (gerçek geçiş sayısı kadar), istek bütçesine etkisi küçük.
        ek_takimlar = set()
        if kaydet and gorulen:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT pandascore_id,
                               COALESCE(team_pandascore_id,
                                        NULLIF(extra_metadata->>'son_takim', '')::bigint)
                        FROM players WHERE pandascore_id = ANY(%s::bigint[])
                    """, (list(gorulen),))
                    eski = dict(cur.fetchall())
            for tid, (_, _, oyuncular) in kadrolar.items():
                for p in oyuncular:
                    e = eski.get(p['id'])
                    if e and e != tid and e not in kadrolar:
                        ek_takimlar.add(e)
        for e in sorted(ek_takimlar):
            oyuncular = self._fetch_team_roster(e, f"takım {e}")
            if oyuncular is None:
                hata += 1
            for p in oyuncular or []:
                sayac[p['id']] += 1
                gorulen.add(p['id'])
            time.sleep(pace)

        coklu = {pid for pid, n in sayac.items() if n > 1}

        toplam = {'takim': len(kadrolar), 'oyuncu': 0, 'serbest': 0,
                  'transfer': 0, 'hata': hata, 'coklu_oyuncu': len(coklu),
                  'ek_kontrol': len(ek_takimlar)}
        bugun = date.today()
        with Database.get_connection() as conn:
            for tid, (ad, oyun, oyuncular) in kadrolar.items():
                tr = ({'coklu': coklu, 'oyun': oyun, 'bugun': bugun,
                       'turk': turk, 'gorulen': gorulen} if kaydet else None)
                r = self._upsert_team_roster(tid, ad, oyuncular, conn, transfer=tr)
                toplam['oyuncu'] += r['upserted']
                toplam['serbest'] += r['flushed']
                toplam['transfer'] += r['transfers']
        logger.info(f"📊 Kadro+transfer: {toplam}")
        return toplam

    # ── 1) Eksik Kadroları Tara (teams → players JOIN) ─────────────────────────

    def sync_missing_rosters(self, batch_size=50):
        """
        teams tablosunda olup players tablosunda HİÇ oyuncusu olmayan
        takımların tamamını işler — limit yok.

        Kullanım:
            python run.py --missing-rosters

        Returns:
            dict: teams_found, teams_processed, players_upserted, errors
        """
        self.ensure_schema()

        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT t.id, t.name
                    FROM teams t
                    WHERE NOT EXISTS (
                        SELECT 1 FROM players p
                        WHERE p.team_pandascore_id = t.id
                    )
                    ORDER BY t.id
                """)
                teams = cur.fetchall()

        if not teams:
            logger.info("✅ Tüm takımların kadroları mevcut.")
            return {'teams_found': 0, 'teams_processed': 0,
                    'players_upserted': 0, 'errors': 0}

        logger.info(f"🔍 Eksik kadro bulunan {len(teams)} takım işlenecek...")
        processed = 0
        upserted  = 0
        errors    = 0

        with Database.get_connection() as conn:
            for idx, (team_id, team_name) in enumerate(teams, 1):
                result = self._fetch_and_upsert_team_players(team_id, team_name, conn)

                if result is None:
                    errors += 1
                elif result['upserted'] > 0:
                    upserted  += result['upserted']
                    processed += 1
                    logger.info(f"  [{idx}/{len(teams)}] ✅ {team_name}: {result['upserted']} oyuncu")
                else:
                    logger.info(f"  [{idx}/{len(teams)}] ➖ {team_name}: boş kadro")

                # Batch arası kısa bekleme (rate-limit koruması)
                delay = 0.2 if (idx % batch_size != 0) else 2.0
                time.sleep(delay)

        logger.info(f"\n📊 Eksik kadro sync:")
        logger.info(f"   İşlenen takım  : {processed}")
        logger.info(f"   Upsert oyuncu  : {upserted}")
        logger.info(f"   Hata           : {errors}")
        return {
            'teams_found':     len(teams),
            'teams_processed': processed,
            'players_upserted': upserted,
            'errors':          errors,
        }

    # ── 2) Lig Bazlı Kadro Senkronizasyonu ────────────────────────────────────

    def sync_league_rosters(self, game_slugs=None, force=False):
        """
        Belirtilen oyunların ana liglerindeki TÜM takımları PandaScore'dan çeker
        ve players tablosuna upsert eder.

        PandaScore endpoint: GET /{game}/leagues/{league_id}/teams

        Args:
            game_slugs: ['valorant','csgo','lol'] veya None → hepsi
            force:      True → mevcut kayıtları da güncelle (transfer sonrası cadde)

        Returns:
            dict: leagues_scanned, teams_found, players_upserted, errors
        """
        self.ensure_schema()
        if game_slugs is None:
            game_slugs = list(MAJOR_LEAGUES.keys())

        leagues_scanned = 0
        teams_found     = 0
        players_upserted = 0
        errors          = 0

        # Her ligin takımlarını topla, de-duplicate et
        all_teams: dict[int, str] = {}   # team_id → team_name

        for slug in game_slugs:
            league_ids = MAJOR_LEAGUES.get(slug, [])
            logger.info(f"\n🎮 {slug.upper()} — {len(league_ids)} lig taranıyor...")

            for lid in league_ids:
                page = 1
                while True:
                    url = f"{self.client.base_url}/{GAME_SLUGS[slug]}/leagues/{lid}/teams"
                    try:
                        resp = requests.get(
                            url,
                            params={
                                'token':    self.client.api_token,
                                'per_page': 50,
                                'page':     page,
                            },
                            timeout=20,
                        )
                    except requests.exceptions.RequestException as exc:
                        logger.warning(f"  ⚠️  lig {lid} p{page}: {exc}")
                        break

                    if resp.status_code == 404:
                        break   # Bu lig artık yok
                    if resp.status_code == 429:
                        logger.info("  ⏳ Rate-limit — 15s bekleniyor...")
                        time.sleep(15)
                        continue
                    if resp.status_code != 200:
                        logger.warning(f"  ⚠️  lig {lid}: API {resp.status_code}")
                        break

                    data = resp.json()
                    if not data:
                        break   # Son sayfa

                    for team in data:
                        tid = team.get('id')
                        if tid:
                            all_teams[tid] = team.get('name', f'Team {tid}')

                    leagues_scanned += 1
                    if len(data) < 50:
                        break   # Son sayfa
                    page += 1
                    time.sleep(0.3)

        teams_found = len(all_teams)
        logger.info(f"\n✅ {leagues_scanned} lig tarandı → {teams_found} benzersiz takım bulundu")

        if not all_teams:
            return {
                'leagues_scanned': leagues_scanned, 'teams_found': 0,
                'players_upserted': 0, 'errors': 0,
            }

        # force=False → zaten oyuncuları olan takımları atla
        if not force:
            with Database.get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT DISTINCT team_pandascore_id
                        FROM players
                        WHERE team_pandascore_id IS NOT NULL
                    """)
                    loaded = {row[0] for row in cur.fetchall()}
            before = len(all_teams)
            all_teams = {k: v for k, v in all_teams.items() if k not in loaded}
            logger.info(f"⏭  {before - len(all_teams)} takım atlandı (zaten yüklü), "
                  f"{len(all_teams)} takım işlenecek")

        logger.info(f"\n👤 {len(all_teams)} takım için kadro çekiliyor...")
        with Database.get_connection() as conn:
            for idx, (team_id, team_name) in enumerate(all_teams.items(), 1):
                result = self._fetch_and_upsert_team_players(team_id, team_name, conn)

                if result is None:
                    errors += 1
                elif result['upserted'] > 0:
                    players_upserted += result['upserted']
                    flush_note = f", {result['flushed']} serbest" if result['flushed'] > 0 else ""
                    logger.info(f"  [{idx}/{len(all_teams)}] ✅ {team_name}: {result['upserted']} oyuncu{flush_note}")
                else:
                    logger.info(f"  [{idx}/{len(all_teams)}] ➖ {team_name}: boş kadro")

                delay = 0.25 if (idx % 50 != 0) else 3.0
                time.sleep(delay)

        logger.info(f"\n📊 Lig bazlı kadro sync:")
        logger.info(f"   Lig tarandı    : {leagues_scanned}")
        logger.info(f"   Takım bulundu  : {teams_found}")
        logger.info(f"   Oyuncu upsert  : {players_upserted}")
        logger.info(f"   Hata           : {errors}")
        return {
            'leagues_scanned':  leagues_scanned,
            'teams_found':      teams_found,
            'players_upserted': players_upserted,
            'errors':           errors,
        }

    # ── 3) Roster Integrity Flush ──────────────────────────────────────────────

    def flush_all_stale_rosters(self, days=90):
        """
        Son `days` gün içinde maçı olan tüm takımlar için PandaScore'dan güncel
        kadroyu çeker ve artık kadroya dahil olmayan oyuncuların
        team_pandascore_id'sini NULL'a çeker (Serbest Oyuncu).

        Transfer olan oyuncular için garantili temizlik:
          - Team A'dan Team B'ye geçen oyuncu: Team B fetch edilince B'ye atanır,
            Team A fetch edilince A kaydı NULL'a çekilir.
          - Emekli / Free agent: herhangi bir team fetch edilmeden önce
            bu metod onların team_id'sini NULL'a çeker.

        Kullanım:
            python run.py --roster-flush
            python run.py --roster-flush --roster-days 30

        Returns:
            dict: teams_checked, players_upserted, players_flushed, errors
        """
        self.ensure_schema()

        with Database.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT t.id, t.name
                    FROM teams t
                    JOIN matches m ON m.team_a_id = t.id OR m.team_b_id = t.id
                    WHERE m.scheduled_at >= NOW() - make_interval(days => %s)
                    ORDER BY t.id
                """, (days,))
                teams = cur.fetchall()

        if not teams:
            logger.info("✅ Aktif takım bulunamadı.")
            return {'teams_checked': 0, 'players_upserted': 0,
                    'players_flushed': 0, 'errors': 0}

        logger.info(f"🧹 Roster Integrity Flush: {len(teams)} aktif takım kontrol ediliyor "
              f"(son {days} gün)...")

        teams_checked    = 0
        players_upserted = 0
        players_flushed  = 0
        errors           = 0

        with Database.get_connection() as conn:
            for idx, (team_id, team_name) in enumerate(teams, 1):
                result = self._fetch_and_upsert_team_players(team_id, team_name, conn)

                if result is None:
                    errors += 1
                else:
                    teams_checked    += 1
                    players_upserted += result['upserted']
                    players_flushed  += result['flushed']
                    if result['flushed'] > 0:
                        logger.info(f"  [{idx}/{len(teams)}] 🔄 {team_name}: "
                              f"{result['upserted']} aktif, {result['flushed']} serbest bırakıldı")

                delay = 0.15 if (idx % 50 != 0) else 2.0
                time.sleep(delay)

        logger.info(f"\n📊 Roster Flush sonucu:")
        logger.info(f"   Takım kontrol  : {teams_checked}")
        logger.info(f"   Oyuncu upsert  : {players_upserted}")
        logger.info(f"   Serbest bırak  : {players_flushed}")
        logger.info(f"   Hata           : {errors}")
        return {
            'teams_checked':    teams_checked,
            'players_upserted': players_upserted,
            'players_flushed':  players_flushed,
            'errors':           errors,
        }
