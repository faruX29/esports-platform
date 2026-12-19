"""
PandaScore API client for fetching esports match data
"""
import requests
import os
import time
from datetime import datetime, timedelta, timezone
import logging

logger = logging.getLogger(__name__)


class PandaScoreClient:
    """Client for interacting with PandaScore API"""
    
    def __init__(self):
        self.base_url = "https://api.pandascore.co"
        self.api_token = os.getenv('PANDASCORE_TOKEN')
        
        if not self.api_token:
            raise ValueError("PANDASCORE_TOKEN not found in environment variables")

    @staticmethod
    def _retry_delay_seconds(response, attempt, base_delay=2.0, max_delay=60.0):
        retry_after = response.headers.get('Retry-After') if response is not None else None
        if retry_after:
            try:
                return max(1.0, float(retry_after))
            except (TypeError, ValueError):
                pass

        delay = base_delay * (2 ** max(0, attempt - 1))
        return min(max_delay, delay)

    def _request_json_with_backoff(self, url, params, label, max_attempts=5, base_delay=2.0,
                                   headers=None):
        last_response = None

        for attempt in range(1, max_attempts + 1):
            response = requests.get(url, params=params, headers=headers, timeout=30)
            last_response = response

            if response.status_code == 429:
                wait_seconds = self._retry_delay_seconds(response, attempt, base_delay=base_delay)
                logger.warning(
                    f"⚠️  {label} rate limited (attempt {attempt}/{max_attempts}); "
                    f"waiting {wait_seconds:.1f}s before retry..."
                )
                time.sleep(wait_seconds)
                continue

            response.raise_for_status()
            payload = response.json()
            logger.info(f"✅ {label} fetched {len(payload)} matches")
            return payload

        if last_response is not None and last_response.status_code == 429:
            logger.error(f"❌ {label} rate limited after {max_attempts} attempts")
            return None

        return None
    
    def get_upcoming_matches(self, game_slug, limit=50, days_ahead=7):
        """
        Fetch upcoming matches from PandaScore API
        
        Args:
            game_slug: Game identifier (valorant, csgo, lol)
            limit: Maximum number of matches to fetch
            days_ahead: Date window for upcoming matches (default: 7 days)
        
        Returns:
            list: List of match data
        """
        url = f"{self.base_url}/{game_slug}/matches/upcoming"

        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        until_utc = now_utc + timedelta(days=max(1, int(days_ahead or 7)))
        now_iso = now_utc.isoformat().replace('+00:00', 'Z')
        until_iso = until_utc.isoformat().replace('+00:00', 'Z')
        
        params = {
            'token': self.api_token,
            'per_page': limit,
            'sort': 'begin_at',
            'range[begin_at]': f'{now_iso},{until_iso}',
        }
        
        try:
            logger.info(f"📥 Fetching from PandaScore API: {game_slug} (next {days_ahead} days)")
            matches = self._request_json_with_backoff(
                url,
                params,
                f"PandaScore upcoming matches for {game_slug} (windowed)",
            )
            if matches is not None:
                logger.info(f"✅ Fetched {len(matches)} matches in date window")
                return matches
            
        except requests.exceptions.RequestException as e:
            logger.warning(f"⚠️  Windowed upcoming request failed: {e}")

        if params.get('range[begin_at]'):
            fallback_params = {
                'token': self.api_token,
                'per_page': limit,
                'sort': 'begin_at',
            }
            try:
                logger.info("↩️ Retrying upcoming fetch without range filter...")
                matches = self._request_json_with_backoff(
                    url,
                    fallback_params,
                    f"PandaScore upcoming matches for {game_slug} (fallback)",
                )
                if matches is not None:
                    logger.info(f"✅ Fetched {len(matches)} matches (fallback)")
                    return matches
            except requests.exceptions.RequestException as fallback_error:
                logger.error(f"❌ API request failed: {fallback_error}")
        return []
    
    def get_running_matches(self, game_slug, limit=50):
        """Fetch currently running (live) matches from PandaScore /running endpoint."""
        url = f"{self.base_url}/{game_slug}/matches/running"
        params = {
            'token': self.api_token,
            'per_page': limit,
        }
        try:
            logger.info(f"📡 Fetching live matches for {game_slug}...")
            matches = self._request_json_with_backoff(
                url, params, f"PandaScore running matches for {game_slug}"
            )
            return matches or []
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ Running matches fetch failed for {game_slug}: {e}")
            return []

    def get_match_by_id(self, match_id):
        """Fetch a single match by ID — used to resolve final score after match leaves /running.

        None döner ama nedeni `self.son_mac_durumu`'nda: 404 (maç yok), 429 (sınır),
        None (ağ/istek hatası). "Yok" ile "şimdi cevap alınamadı" ayrı tutulmalı.
        """
        url = f"{self.base_url}/matches/{match_id}"
        params = {'token': self.api_token}
        self.son_mac_durumu = None
        try:
            response = requests.get(url, params=params, timeout=30)
            self.son_mac_durumu = response.status_code
            if response.status_code == 404:
                logger.warning(f"⚠️  Match {match_id} not found on PandaScore (404)")
                return None
            if response.status_code == 429:
                logger.warning(f"⚠️  Rate limited fetching match {match_id}")
                return None
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ get_match_by_id({match_id}) failed: {e}")
            return None

    def get_past_matches(self, game_slug, limit=50, page=1):
        """
        Fetch past (finished) matches from PandaScore API
        
        Args:
            game_slug: Game identifier (valorant, csgo, lol)
            limit: Maximum number of matches to fetch
            page: Page number for pagination (default: 1)
        
        Returns:
            list: List of past match data
        """
        url = f"{self.base_url}/{game_slug}/matches/past"
        
        params = {
    'token': self.api_token,
    'per_page': limit,
    'page': page,
    'sort': '-begin_at',
    'filter[status]': 'finished'  # YENİ! Sadece finished maçlar
    }
        
        try:
            logger.info(f"📥 Fetching past matches (page {page})")
            matches = self._request_json_with_backoff(
                url,
                params,
                f"PandaScore past matches page {page}",
            )
            if matches is not None:
                logger.info(f"✅ Fetched {len(matches)} past matches from page {page}")
                return matches
            
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ API request failed: {e}")
        return []

    def get_finished_between(self, game_slug, baslangic, bitis) -> list:
        """İki an (UTC datetime) arasında biten tüm maçlar, sayfa sayfa.

        Diğer metotların aksine hatayı YUTMAZ: sağlık raporu "alınamadı"yı "maç yok"
        sanmasın. Token başlıkta gider; URL'de olsaydı hata metniyle e-postaya düşerdi.
        """
        maclar, sayfa = [], 1
        while True:
            parca = self._request_json_with_backoff(
                f"{self.base_url}/{game_slug}/matches/past",
                {'range[end_at]': f'{baslangic:%Y-%m-%dT%H:%M:%SZ},{bitis:%Y-%m-%dT%H:%M:%SZ}',
                 'filter[status]': 'finished', 'per_page': 100, 'page': sayfa},
                f"{game_slug} biten maçlar sayfa {sayfa}",
                headers={'Authorization': f'Bearer {self.api_token}'},
            )
            if parca is None:
                raise RuntimeError(f'PandaScore {game_slug} biten maçları vermedi (istek sınırı)')
            maclar.extend(parca)
            if len(parca) < 100:
                return maclar
            sayfa += 1

    # ── Geçmiş backfill: büyük turnuvalar (tier A/S) ──────────────────────────
    def get_tournaments_by_tier(self, game_slug, tiers='s,a', page=1, per_page=100,
                                since_iso=None, until_iso=None):
        """
        Tier A/S turnuvaları listeler (geçmiş backfill kapsamını tanımlamak için).
        since_iso/until_iso verilirse begin_at aralığıyla filtreler.
        """
        url = f"{self.base_url}/{game_slug}/tournaments"
        params = {
            'token': self.api_token,
            'per_page': per_page,
            'page': page,
            'sort': '-begin_at',
            'filter[tier]': tiers,
        }
        if since_iso and until_iso:
            params['range[begin_at]'] = f'{since_iso},{until_iso}'
        try:
            data = self._request_json_with_backoff(
                url, params, f"{game_slug} tier={tiers} tournaments page {page}"
            )
            return data or []
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ Tournaments fetch failed: {e}")
            return []

    def get_matches_by_tournament(self, game_slug, tournament_id, page=1, per_page=100):
        """Bir turnuvanın FINISHED maçlarını (tam obje: opponents+results) çeker."""
        url = f"{self.base_url}/{game_slug}/matches"
        params = {
            'token': self.api_token,
            'per_page': per_page,
            'page': page,
            'sort': 'begin_at',
            'filter[tournament_id]': tournament_id,
            'filter[status]': 'finished',
        }
        try:
            data = self._request_json_with_backoff(
                url, params, f"{game_slug} tournament {tournament_id} matches page {page}"
            )
            return data or []
        except requests.exceptions.RequestException as e:
            logger.error(f"❌ Tournament matches fetch failed: {e}")
            return []