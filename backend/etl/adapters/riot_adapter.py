"""Riot API adaptörü — yalnız iskelet (gerçek veri kaynağı YOK).

9 Ara 2026: Bu sınıf eskiden maç ve oyuncu kimliğinden sha1 ile "deterministik sahte"
(mock) K/D/A, kafa vuruşu ve kazanma oranı üretiyordu. Kadrosu boş maçta "Takım P1-P5"
diye uydurma oyuncu da açıyordu. Bunun için her senkronda valorant-api.com ve ddragon'a
istek atıyordu, ama o istekler yalnız rastgeleliği besliyordu. Üretilen satırlar
`MultiSourceDataAggregator` üzerinden maç ham verisine giriyordu. Kontrol edildi:
`player_match_stats`'a ve son maçların `raw_data`'sına hiç yazılmamış. Yine de yanlış
bağlanırsa sitede sahte istatistik yayınlanırdı → üretim kaldırıldı.

Arayüz korunuyor (`sync_matches.py` aggregator'a bu sınıfı veriyor): metodlar boş döner,
aggregator boş sonucu atlar. Gerçek Riot verisi gelirse (resmi API + şartlar önce) buraya
yazılır; uydurma değer döndürülmez.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from etl.adapters.base_adapter import BaseDataAdapter


class RiotAdapter(BaseDataAdapter):
    """Riot adaptörü iskeleti: veri kaynağı bağlı değil, her çağrı boş döner."""

    source_name = "riot"

    def __init__(self) -> None:
        self.api_key = os.getenv("RIOT_API_KEY", "")
        self.region = os.getenv("RIOT_REGION", "europe")
        self.enabled = True

    def ensure_schema(self) -> None:
        return None

    def enrich_tournaments(self, limit: int = 50) -> Dict[str, int]:
        return {"processed": 0, "updated": 0, "skipped": 0}

    def enrich_teams(self, limit: int = 50) -> Dict[str, int]:
        return {"processed": 0, "updated": 0, "skipped": 0}

    def enrich_players(self, limit: int = 50) -> Dict[str, int]:
        return {"processed": 0, "updated": 0, "skipped": 0}

    def run(self, limit: int = 50, sections: tuple[str, ...] = ("all",)) -> Dict[str, Dict[str, int]]:
        return {
            "status": {
                "processed": 0,
                "updated": 0,
                "skipped": 0,
                "enabled": 1,
            }
        }

    def fetch_match_history(self, context: Dict[str, Any], limit: int = 5) -> List[Dict[str, Any]]:
        """Gerçek kaynak yok → boş liste (eskiden sahte oyuncu metrikleri dönüyordu)."""
        return []

    def fetch_match_detail(
        self,
        context: Dict[str, Any],
        external_match_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Gerçek kaynak yok → None (aggregator bu kaynağı atlar)."""
        return None
