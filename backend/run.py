"""
Main entry point for Esports Data Platform ETL
Usage: python run.py [options]
"""
import argparse
import logging
import sys
from datetime import datetime, timezone
from utils.logger import setup_logging
from etl.sync_matches import MatchSyncer
from etl.predict import MatchPredictor
from etl.sync_players import PlayerStatsSyncer
from etl.adapters import GeminiAdapter
from etl.news_generator import NewsGenerator

logger = logging.getLogger(__name__)


def main():
    """Main entry point with command-line arguments"""
    setup_logging()
    parser = argparse.ArgumentParser(
        description='Sync esports data from PandaScore to Supabase'
    )

    parser.add_argument(
        '--game',
        type=str,
        default='valorant',
        choices=['valorant', 'csgo', 'lol'],
        help='Game to sync (default: valorant)'
    )

    parser.add_argument(
        '--limit',
        type=int,
        default=50,
        help='Maximum number of matches to fetch (default: 50)'
    )

    parser.add_argument(
        '--upcoming-days',
        type=int,
        default=7,
        help='Upcoming match sync date window in days (default: 7)'
    )

    parser.add_argument(
        '--sync-matches',
        action='store_true',
        help='Backward-compatible no-op flag. Match sync is already default behavior.'
    )

    parser.add_argument(
        '--all-games',
        action='store_true',
        help='Sync all games (valorant, csgo, lol)'
    )

    parser.add_argument(
        '--past',
        action='store_true',
        help='Sync past (finished) matches instead of upcoming'
    )
    parser.add_argument(
        '--page',
        type=int,
        default=1,
        help='Page number for past matches (default: 1)'
    )

    parser.add_argument(
        '--predict',
        action='store_true',
        help='Run AI predictions on upcoming matches'
    )

    parser.add_argument(
        '--stats',
        action='store_true',
        help='Extract match stats from raw_data into match_stats table (fast, no API call)'
    )

    parser.add_argument(
        '--players',
        action='store_true',
        help='Sync player rosters from PandaScore /teams/{id} endpoint'
    )

    parser.add_argument(
        '--roster-days',
        type=int,
        default=90,
        help='sync_all_active_rosters için kaç günlük geçmişe bakılsın (varsayılan: 90)'
    )

    parser.add_argument(
        '--roster-force',
        action='store_true',
        help='Zaten yüklü kadroları da yeniden çek (güncellik için)'
    )

    parser.add_argument(
        '--missing-rosters',
        action='store_true',
        help='teams tablosunda olup players tablosunda olmayan TÜM takımları sync et'
    )

    parser.add_argument(
        '--league-sync',
        action='store_true',
        help='Ana liglerdeki (VCT/ESL/LEC vb.) tüm takım kadrolarını çek'
    )

    parser.add_argument(
        '--league-games',
        nargs='+',
        choices=['valorant', 'csgo', 'lol'],
        default=None,
        help='--league-sync için hangi oyunlar (varsayılan: hepsi)'
    )

    parser.add_argument(
        '--live',
        action='store_true',
        help='Sadece live (running) maçları senkronize et — sık polling için tasarlandı',
    )

    parser.add_argument(
        '--turnuva-tazele',
        type=int,
        nargs='?',
        const=3,
        default=None,
        metavar='GUN',
        help='Süren ya da son GUN günde (varsayılan 3) biten S/A/B ve Türk takımlı turnuvaların biten '
             'maçlarını turnuva bazında yeniden çek (eksik maç, sonradan düzelen takım)',
    )
    parser.add_argument(
        '--fix-stale',
        action='store_true',
        help='X saat önce başlamış ama hâlâ running olan maçları finished yap',
    )
    parser.add_argument(
        '--stale-hours',
        type=int,
        default=6,
        help='--fix-stale için eşik (saat, varsayılan: 6)',
    )

    parser.add_argument(
        '--fix-orphans',
        action='store_true',
        help='DB\'deki tüm running maçları PandaScore\'dan çek, final skor+status\'ü güncelle',
    )
    parser.add_argument(
        '--clean-stale-matches',
        action='store_true',
        help='Planlı zamanı geçmiş ama hâlâ not_started olan "hayalet" maçları toplu temizle (bulk)',
    )
    parser.add_argument(
        '--backfill-history',
        action='store_true',
        help='Geçmiş büyük turnuvaların (tier A/S) maçlarını çek + lean upsert (sonuç-only)',
    )
    parser.add_argument(
        '--backfill-since-year',
        type=int,
        default=2014,
        help='--backfill-history başlangıç yılı (varsayılan: 2014)',
    )
    parser.add_argument(
        '--backfill-games',
        type=str,
        default='lol,csgo,valorant',
        help='--backfill-history oyunları (virgüllü, varsayılan: lol,csgo,valorant)',
    )

    parser.add_argument(
        '--roster-flush',
        action='store_true',
        help='Roster Integrity Flush: kadroda olmayan oyuncuların team_id\'sini NULL yap',
    )
    parser.add_argument(
        '--roster-transfers',
        action='store_true',
        help='Önemli takımların (S/A/B + TR) kadrolarını güncelle, kadro farkından '
             'transfer kaydı üret (Liquipedia 21 Eyl 2026 kapandı; yeni transfer kaynağı)',
    )
    parser.add_argument(
        '--roster-turk',
        action='store_true',
        help='--roster-transfers\'ın yalnız Türk takımları (turk_takimlar, son 60 günde maçı '
             'olan) sürümü; kadro işinin her koşusunda, Türk transferi günlük işi beklemesin',
    )
    parser.add_argument(
        '--roster-baseline',
        action='store_true',
        help='--roster-transfers ile: TABAN ÇİZGİSİ, kadroları güncelle ama transfer YAZMA '
             '(ilk koşu; Liquipedia/PandaScore farkları transfer değil)',
    )

    parser.add_argument(
        '--accuracy-check',
        action='store_true',
        help='AI tahmin başarı oranını hesapla (prediction_team_a vs winner_id)',
    )
    parser.add_argument(
        '--accuracy-days',
        type=int,
        default=30,
        help='--accuracy-check için kaç günlük geçmişe bakılsın (0 = tüm zamanlar, varsayılan: 30)',
    )

    parser.add_argument(
        '--generate-news',
        action='store_true',
        help='Son 24 saatte biten maçlar için LLM (Gemini) ile Türkçe haber makalesi üret',
    )
    parser.add_argument(
        '--news-hours',
        type=int,
        default=24,
        help='--generate-news için kaç saate kadar geriye bakılsın (varsayılan: 24)',
    )

    parser.add_argument(
        '--generate-previews',
        action='store_true',
        help='Yaklaşan yüksek-tier (S/A) maçlar için LLM ile Türkçe maç önizlemesi üret',
    )

    parser.add_argument(
        '--generate-transfers',
        action='store_true',
        help='roster_changes (news_generated=false) için LLM ile Türkçe transfer haberi üret',
    )
    parser.add_argument(
        '--generate-tournament-recaps',
        action='store_true',
        help='Yakında biten tier S/A turnuvalar için LLM sonuç-özeti (recap) üret',
    )
    parser.add_argument(
        '--generate-weekly',
        action='store_true',
        help='Haftalık haberler: Türk takımlarının haftası + Fextopus\'u yanıltan maçlar '
             '(Pazartesi sabahı, önceki Pzt-Paz)',
    )
    parser.add_argument(
        '--hafta',
        type=str,
        default=None,
        help='--generate-weekly için haftanın Pazartesi\'si (YYYY-AA-GG). Boşsa önceki hafta',
    )
    parser.add_argument(
        '--weekly-dry-run',
        action='store_true',
        help='--generate-weekly ile: raporları logla, LLM\'e gitme, kaydetme',
    )
    parser.add_argument(
        '--preview-hours',
        type=int,
        default=48,
        help='--generate-previews için kaç saat ileriye bakılsın (varsayılan: 48)',
    )

    args = parser.parse_args()

    logger.info("=" * 60)
    logger.info("🚀 ESPORTS DATA PLATFORM - ETL")
    logger.info(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 60)

    syncer = MatchSyncer()
    total_stats = {'fetched': 0, 'cleaned': 0, 'synced': 0}

    # ── Live-only sync (--live flag) ──────────────────────────────────────────
    if args.live:
        games = ['valorant', 'csgo', 'lol'] if args.all_games else [args.game]
        total_live = {'fetched': 0, 'cleaned': 0, 'synced': 0}
        all_live_ids = set()
        for game in games:
            r = syncer.sync_running_matches(game, limit=args.limit)
            all_live_ids |= r.get('live_ids', set())
            for k in total_live:
                total_live[k] += r.get(k, 0)
        logger.info(f"📡 Live sync done — synced {total_live['synced']} running matches")

        # Orphan resolution: tüm oyunların live_id birleşimiyle TEK seferde
        # (oyun-slug'ından bağımsız → 'cs-go'/'league-of-legends' slug bug'ı yok).
        # --fix-orphans verilirse cap'i yükselt (backlog temizliği için).
        resolved = syncer.resolve_orphans(all_live_ids, cap=40 if args.fix_orphans else 15)
        logger.info(f"🔍 Orphan resolution: {resolved} maç finished'a güncellendi")

        # Stale not_started temizliği (planlı zamanı geçmiş hayalet maçlar) — cron
        # zamanla temizler; --fix-orphans ile daha büyük batch
        stale = syncer.resolve_stale_upcoming(hours_ago=6, cap=40 if args.fix_orphans else 20)
        logger.info(f"🔍 Stale upcoming resolution: {stale} maç güncellendi")

        # Canlı maç istatistiklerini de güncelle (harita/KDA/tur skoru)
        ps = PlayerStatsSyncer()
        ps.ensure_schema()
        stats_count = ps.sync_match_stats(limit=50)
        logger.info(f"📊 Live stats refreshed — {stats_count} matches processed")
        return

    has_non_enrichment_work = any([
        args.predict,
        args.stats,
        args.missing_rosters,
        args.league_sync,
        args.roster_flush,
        args.fix_stale,
        args.past,
        args.all_games,
        args.accuracy_check,
        args.generate_news,
    ])
    # Saf zenginleştirme/LLM-üretim işleri mevcut DB verisini okur; PandaScore maç
    # sync'ine ihtiyaç duymaz. Tek başına çalıştıklarında (cron'daki içerik
    # job'ları) gereksiz bir valorant sync tetiklemesinler.
    # --players da burada (17 Aralık 2026): kadro işi match-sync ile AYNI ANDA koşar;
    # valorant maçlarını ikinci kez yazınca tahmin adımıyla deadlock'a girdi, koşu düştü.
    enrichment_only = any([
        args.players,
        args.generate_transfers,
        args.generate_previews,
        args.generate_tournament_recaps,
        args.generate_weekly,
        args.roster_transfers,
        args.roster_turk,
    ])
    should_sync_matches = has_non_enrichment_work or not enrichment_only

    if should_sync_matches:
        if args.all_games:
            games = ['valorant', 'csgo', 'lol']
        else:
            games = [args.game]

        for game in games:
            # limit'i artır: 50 → 200, past modda daha fazla sayfa tara
            stats = syncer.sync_game_matches(
                game,
                limit=args.limit,
                past=args.past,
                page=args.page if args.past else 1,
                upcoming_days=args.upcoming_days,
            )

            total_stats['fetched'] += stats.get('fetched', 0)
            total_stats['cleaned'] += stats.get('cleaned', 0)
            total_stats['synced'] += stats.get('synced', 0)

        logger.info("\n" + "=" * 60)
        logger.info("📊 TOTAL SYNC RESULTS")
        logger.info(f"   Games synced: {len(games)}")
        logger.info(f"   Fetched: {total_stats['fetched']} matches")
        logger.info(f"   Cleaned: {total_stats['cleaned']} matches")
        logger.info(f"   Synced:  {total_stats['synced']} matches")
        logger.info("=" * 60)
    else:
        logger.info("\nℹ️ Skipping PandaScore match sync (yalnız içerik/kadro işi).")

    # Tahmin/istatistikten ÖNCE: eksik biten maçlar Elo geçmişine de girsin.
    if args.turnuva_tazele is not None:
        syncer.tazele_aktif_turnuvalar(gun=args.turnuva_tazele)

    # AI Predictions
    if args.predict:
        logger.info("\n" + "=" * 60)
        logger.info("🧠 AI MATCH PREDICTIONS")
        logger.info("=" * 60)

        predictor = MatchPredictor()

        # Past mode ise finished maçlara tahmin yap
        if args.past:
            predictions = predictor.predict_finished_matches(limit=args.limit or 150)
        else:
            predictions = predictor.predict_upcoming_matches(limit=150)

        logger.info(f"\n✅ Generated {len(predictions)} predictions")
        logger.info("=" * 60)

    # Match Stats (raw_data → match_stats tablosu, API çağrısı yok)
    if args.stats:
        logger.info("\n" + "=" * 60)
        logger.info("📊 MATCH STATS SYNC")
        logger.info("=" * 60)
        ps = PlayerStatsSyncer()
        ps.ensure_schema()
        # limit'i 200 → 2000 yap: daha fazla geçmiş maç işle
        stats_limit = max(args.limit * len(games) * 10, 2000)
        count = ps.sync_match_stats(limit=stats_limit)
        logger.info(f"✅ {count} maç işlendi")
        logger.info("=" * 60)

    # Player Rosters ── eski davranış: sadece DB'deki yeni takımlar
    if args.players:
        logger.info("\n" + "=" * 60)
        logger.info(f"👤 ACTIVE ROSTER SYNC (son {args.roster_days} gün, "
              f"force={args.roster_force})")
        logger.info("=" * 60)
        ps = PlayerStatsSyncer()
        result = ps.sync_all_active_rosters(
            days=args.roster_days,
            force=args.roster_force,
        )
        logger.info(f"✅ {result['players_upserted']} oyuncu | "
              f"{result['teams_processed']} takım")
        logger.info("=" * 60)

    # ── --roster-transfers: kadro güncelle + kadro farkından transfer ──────────
    if args.roster_transfers or args.roster_turk:
        logger.info("\n" + "=" * 60)
        logger.info("🔁 KADRO + TRANSFER TESPİTİ (PandaScore kadro farkı"
                    f"{', yalnız Türk takımları' if args.roster_turk else ''})")
        logger.info("=" * 60)
        sonuc = PlayerStatsSyncer().sync_notable_rosters(
            kaydet=not args.roster_baseline, sadece_turk=args.roster_turk)
        logger.info(f"✅ {sonuc['takim']} takım | {sonuc['transfer']} transfer | "
                    f"{sonuc['serbest']} serbest | {sonuc['coklu_oyuncu']} çoklu-takım oyuncu atlandı")
        logger.info("=" * 60)

    # ── --missing-rosters: DB'deki tüm eksik kadrolar ─────────────────────────
    if args.missing_rosters:
        logger.info("\n" + "=" * 60)
        logger.info("🔍 MISSING ROSTER SYNC (teams tablosundaki tüm eksikler)")
        logger.info("=" * 60)
        ps = PlayerStatsSyncer()
        result = ps.sync_missing_rosters()
        logger.info(f"✅ {result['players_upserted']} oyuncu | "
              f"{result['teams_processed']} takım işlendi | "
              f"{result['errors']} hata")
        logger.info("=" * 60)

    # ── --league-sync: lig bazlı tam tarama ───────────────────────────────────
    if args.league_sync:
        logger.info("\n" + "=" * 60)
        games_label = ', '.join(args.league_games or ['valorant', 'csgo', 'lol'])
        logger.info(f"🏆 LEAGUE ROSTER SYNC ({games_label}, force={args.roster_force})")
        logger.info("=" * 60)
        ps = PlayerStatsSyncer()
        result = ps.sync_league_rosters(
            game_slugs=args.league_games,
            force=args.roster_force,
        )
        logger.info(f"✅ {result['players_upserted']} oyuncu | "
              f"{result['teams_found']} takım bulundu | "
              f"{result['leagues_scanned']} lig tarandı | "
              f"{result['errors']} hata")
        logger.info("=" * 60)

    # ── --roster-flush: Kadro bütünlüğü temizliği ────────────────────────────
    if args.roster_flush:
        logger.info("\n" + "=" * 60)
        logger.info(f"🧹 ROSTER INTEGRITY FLUSH (son {args.roster_days} gün)")
        logger.info("=" * 60)
        ps = PlayerStatsSyncer()
        result = ps.flush_all_stale_rosters(days=args.roster_days)
        logger.info(f"✅ {result['players_flushed']} oyuncu serbest bırakıldı | "
              f"{result['players_upserted']} upsert | "
              f"{result['teams_checked']} takım | "
              f"{result['errors']} hata")
        logger.info("=" * 60)

    if args.fix_stale:
        logger.info("\n🕒 Stale match cleanup...")
        syncer.mark_stale_matches_finished(hours_ago=args.stale_hours)

    if args.fix_orphans:
        logger.info("\n🔍 Manual orphan resolution (tüm running maçlar PandaScore'a karşı doğrulanıyor)...")
        # live_ids=set() → tüm running maçlar doğrulanır. Yüksek cap ile tek
        # geçişte backlog temizlenir (get_match_by_id gerçek status döndürür).
        total = syncer.resolve_orphans(set(), cap=500)
        logger.info(f"✅ Orphan resolution tamamlandı — {total} maç güncellendi")

    if args.clean_stale_matches:
        logger.info("\n🧹 Bulk stale not_started temizliği (hayalet maçlar)...")
        total = syncer.resolve_stale_upcoming(hours_ago=6, bulk=True)
        logger.info(f"✅ Bulk stale cleanup tamamlandı — {total} maç güncellendi")

    if args.backfill_history:
        since_iso = f"{args.backfill_since_year}-01-01T00:00:00Z"
        until_iso = datetime.now(timezone.utc).isoformat()
        games = [g.strip() for g in args.backfill_games.split(',') if g.strip()]
        logger.info(f"\n📚 Geçmiş backfill (tier A/S, {args.backfill_since_year}→bugün) — {games}")
        result = syncer.backfill_big_tournaments(games, since_iso=since_iso, until_iso=until_iso)
        logger.info(f"✅ Backfill sonucu: {result}")

    if args.accuracy_check:
        logger.info("\n" + "=" * 60)
        logger.info("🎯 AI PREDICTION ACCURACY CHECK")
        logger.info("=" * 60)
        predictor = MatchPredictor()
        result = predictor.calculate_prediction_accuracy(days=args.accuracy_days)
        logger.info(
            f"📊 Accuracy sonucu: {result['correct']}/{result['total']} "
            f"doğru → %{result['accuracy_pct']}"
        )

    # Üretim hatası tek tek yutuluyor; hiçbiri yazılamadıysa iş kırmızı bitsin ki alarm gitsin
    # (8 Kas: SDK 3.0.0 her çağrıyı reddetti, 10 koşu yeşil bitti, 48 saat sonra fark edildi).
    # Hiç deneme yoksa ya da en az biri yazıldıysa hata sayılmaz.
    basarisiz_uretim = []

    def _uretim_sonucu(ad, sonuc):
        if sonuc["failed"] and not sonuc["generated"]:
            basarisiz_uretim.append(ad)

    if args.generate_news:
        logger.info("\n" + "=" * 60)
        logger.info("📰 LLM NEWS GENERATION (Gemini)")
        logger.info("=" * 60)
        try:
            llm = GeminiAdapter()
            generator = NewsGenerator(llm)
            result = generator.generate_pending(hours_back=args.news_hours)
            _uretim_sonucu("maç haberi", result)
            logger.info(
                f"✅ Haber üretimi tamamlandı — "
                f"deneme: {result['attempted']} | "
                f"yazıldı: {result['generated']} | "
                f"hata: {result['failed']}"
            )
        except Exception as news_err:
            logger.error(f"❌ Haber üretimi başlatılamadı: {news_err}")
            basarisiz_uretim.append("maç haberi")
        logger.info("=" * 60)

    if args.generate_transfers:
        logger.info("\n" + "=" * 60)
        logger.info("🔁 LLM TRANSFER NEWS GENERATION (Gemini)")
        logger.info("=" * 60)
        try:
            llm = GeminiAdapter()
            generator = NewsGenerator(llm)
            result = generator.generate_transfers(limit=15)
            _uretim_sonucu("transfer haberi", result)
            logger.info(
                f"✅ Transfer haberi üretimi tamamlandı — "
                f"deneme: {result['attempted']} | yazıldı: {result['generated']} | hata: {result['failed']}"
            )
        except Exception as tr_err:
            logger.error(f"❌ Transfer haberi üretimi başlatılamadı: {tr_err}")
            basarisiz_uretim.append("transfer haberi")
        logger.info("=" * 60)

    if args.generate_tournament_recaps:
        logger.info("\n" + "=" * 60)
        logger.info("🏆 LLM TOURNAMENT RECAP GENERATION (Gemini)")
        logger.info("=" * 60)
        try:
            llm = GeminiAdapter()
            generator = NewsGenerator(llm)
            result = generator.generate_tournament_recaps(days_back=21, limit=8)
            _uretim_sonucu("turnuva özeti", result)
            logger.info(
                f"✅ Turnuva recap üretimi tamamlandı — "
                f"deneme: {result['attempted']} | yazıldı: {result['generated']} | hata: {result['failed']}"
            )
        except Exception as tr_err:
            logger.error(f"❌ Turnuva recap üretimi başlatılamadı: {tr_err}")
            basarisiz_uretim.append("turnuva özeti")
        logger.info("=" * 60)

    if args.generate_weekly:
        logger.info("\n" + "=" * 60)
        logger.info("🗓️  HAFTALIK HABERLER (Türk takımları + Fextopus'u yanıltan maçlar)")
        logger.info("=" * 60)
        from datetime import date as _date
        from etl.weekly_news import HaftalikUretici
        pzt = _date.fromisoformat(args.hafta) if args.hafta else None
        if args.weekly_dry_run:
            uretici = HaftalikUretici.__new__(HaftalikUretici)   # LLM kurulmaz
        else:
            uretici = HaftalikUretici(GeminiAdapter())
        result = uretici.generate_weekly(pzt, yaz=not args.weekly_dry_run)
        logger.info(f"✅ Haftalık: yazıldı {result['generated']} | atlandı {result['skipped']} | hata {result['failed']}")
        if result["failed"]:
            # İş akışı kırmızıya dönsün: haftada bir koşuyor, sessiz kalırsa hafta kaçar
            sys.exit(1)
        logger.info("=" * 60)

    if args.generate_previews:
        logger.info("\n" + "=" * 60)
        logger.info("🔮 LLM MATCH PREVIEW GENERATION (Gemini)")
        logger.info("=" * 60)
        try:
            llm = GeminiAdapter()
            generator = NewsGenerator(llm)
            result = generator.generate_previews(hours_ahead=args.preview_hours)
            _uretim_sonucu("önizleme", result)
            logger.info(
                f"✅ Önizleme üretimi tamamlandı — "
                f"deneme: {result['attempted']} | "
                f"yazıldı: {result['generated']} | "
                f"hata: {result['failed']}"
            )
        except Exception as prev_err:
            logger.error(f"❌ Önizleme üretimi başlatılamadı: {prev_err}")
            basarisiz_uretim.append("önizleme")
        logger.info("=" * 60)

    if basarisiz_uretim:
        logger.error(f"❌ Hiçbiri yazılamadı: {', '.join(basarisiz_uretim)}")
        sys.exit(1)

if __name__ == "__main__":
    main()