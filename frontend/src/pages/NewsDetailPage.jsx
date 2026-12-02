import { useCallback, useEffect, useMemo, useState } from 'react'
import { yuzde } from '../utils/dil'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { supabase, subscribeToNewsComments } from '../supabaseClient'
import { useAuth } from '../context/AuthContext'
import { useUser } from '../context/UserContext'
import { isTurkishTeam, turkTakimlariYukle } from '../constants'
import { tournamentDisplayName } from '../utils/tournamentDisplay'
import {
  buildStoryVisuals,
  normalizeTier,
  storyExplainability,
  weeklyCover,
} from '../utils/newsStories'
import { GAMES } from '../context/GameContext'
import { normalizeGameId } from '../utils/gameUtils'

// "csgo" slug'ı "CSGO" yazıyordu → oyunun kısa adı (CS2 / VAL / LoL)
function oyunEtiketi(slug) {
  const id = normalizeGameId(slug)
  return GAMES.find(g => g.id === id)?.shortLabel || 'ESPOR'
}
import {
  getScoutEmblem,
  getScoutRank,
  getScoutVoteDelta,
  normalizeScoutScore,
} from '../utils/scoutRank'
import InitialsImage from '../components/InitialsImage'
import FextopusIcon from '../components/FextopusIcon'
import ShareButton from '../components/ShareButton'
import LikeButton from '../components/LikeButton'
import SeoHead from '../components/SeoHead'
import NewsCover, { scoreFromHero } from '../components/NewsCover'
import { cleanDisplayName } from '../utils/nameCleaner'
import { buildNewsSlug, parseNewsRef } from '../utils/newsSlug'
import { getEsportsName } from '../utils/esportsName'
import { X as XIcon, MessageSquare, Swords, Trophy, UserRound, Flag, Check } from 'lucide-react'
import { FEXT, yazi } from '../theme'
import { isUncertainPrediction, fextopusSonucu, tahminVeriYok, verisizTakimAdlari, VERI_YOK_METNI } from '../utils/prediction'
import { Damga } from '../components/Animasyon'
import { useAcilisGecisi } from '../hooks/useHareket'
import { KullaniciHatasi, hataMetni } from '../utils/hataMetni'

function isMissingTableError(error, tableName) {
  const code = error?.code || ''
  const message = String(error?.message || '').toLowerCase()
  return code === '42P01' || message.includes(tableName) || (message.includes('relation') && message.includes('does not exist'))
}

function explainCommentInsertError(error) {
  const code = String(error?.code || '').trim()
  const message = String(error?.message || '').toLowerCase()

  if (code === '42501' || message.includes('row-level security') || message.includes('rls')) {
    return 'Yorum izni reddedildi. Giriş yapıp tekrar dene.'
  }
  if (code === '23505') {
    return 'Aynı yorum tekrarlandı. Farklı bir şey yaz.'
  }
  if (code === '23514') {
    return 'Yorum metni geçerli değil. Metni kontrol et.'
  }

  return 'Yorum gönderilemedi, tekrar dene.'
}

function classifyCommentInsertIssue(error) {
  const code = String(error?.code || '').trim()
  const message = String(error?.message || '').toLowerCase()

  if (code === '42501' || message.includes('row-level security') || message.includes('rls') || message.includes('permission denied')) {
    return 'RLS'
  }
  if (code === '42703' || message.includes('schema cache') || (message.includes('column') && message.includes('news_comments'))) {
    return 'SCHEMA'
  }
  if (code === '23502' || code === '23514') {
    return 'DATA'
  }
  return 'UNKNOWN'
}

const TABLE_EXISTS_CACHE = new Map()

// Cümle içindeki küçük link: dokunma alanı 44 px, dolgu kadar negatif kenar boşluğu
// satırın yerleşimini değiştirmez.
const DOKUNMA_LINKI = { color: FEXT.accentText, textDecoration: 'none', fontWeight: 600, display: 'inline-block', padding: '13px 0', margin: '-13px 0' }
const COMMENT_CONTENT_COLUMN = 'content'

// Tablo var sayılır; asıl sorgu "tablo yok" hatası verirse (isMissingTableError)
// önbelleğe false yazılır. information_schema'ya sormuyoruz: şema API'de açık
// değil, her haber açılışında 406 dönüyordu.
function checkTable(tableName) {
  return TABLE_EXISTS_CACHE.get(tableName) ?? true
}

function fmtDate(iso) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('tr-TR', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}


/** news_articles transfer satırını detay sayfası story şekline çevirir. */
function mapTransferRowToStory(row) {
  return {
    id: `transfer_${row.id}`,
    matchId: null,
    status: 'transfer',
    variant: 'transfer',
    publishedAt: row.created_at,
    title: row.title || '',
    summary: row.summary || '',
    content: row.content || '',
    heroScore: row.hero_score || '',
    visuals: {
      gameId: row.game_slug || null,
      gameLabel: oyunEtiketi(row.game_slug),
      gameColor: FEXT.accent,
      // Transferin seviyesi yok (ETL sabit 'C' yazar) → kapakta "Tier C" gösterme
      tier: null,
      tournamentName: row.tournament_name || 'Transfer Haberi',
      // Takım ID'si varsa ona, yoksa tam ada bakılır (turk_takimlar)
      turkish: Boolean(
        isTurkishTeam({ id: row.ekler?.eski_takim_id ?? null, name: row.team_a_name })
        || isTurkishTeam({ id: row.ekler?.yeni_takim_id ?? null, name: row.team_b_name }),
      ),
      // ID'ler ekler'den (backend/sql/news_ekler.sql); yoksa bağlantı çıkmaz, ad yine görünür
      teamA: { id: row.ekler?.eski_takim_id ?? null, name: row.team_a_name, logo_url: row.team_a_logo },
      teamB: { id: row.ekler?.yeni_takim_id ?? null, name: row.team_b_name, logo_url: row.team_b_logo },
    },
    player: row.ekler?.oyuncu_id ? { id: row.ekler.oyuncu_id, name: row.hero_score } : null,
    source: { kaynak: row.ekler?.kaynak || null },
  }
}

/** news_articles haftalık satırını (turk_haftasi / surprizler) story şekline çevirir. */
function mapWeeklyRowToStory(row) {
  return {
    id: `haftalik_${row.id}`,
    matchId: null,
    status: 'haftalik',
    variant: row.variant,
    publishedAt: row.created_at,
    title: row.title || '',
    summary: row.summary || '',
    content: row.content || '',
    heroScore: row.hero_score || '',
    visuals: {
      gameId: null,
      gameLabel: 'ESPOR',
      gameColor: FEXT.accent,
      tier: null,
      tournamentName: row.tournament_name || 'Haftalık Özet',
      turkish: row.variant === 'turk_haftasi',
      weekly: weeklyCover(row),
      teamA: {},
      teamB: {},
    },
    ekler: row.ekler || {},
    source: {},
  }
}

/** news_articles turnuva-recap satırını detay sayfası story şekline çevirir. */
function mapTournamentRowToStory(row) {
  return {
    id: `tournament_${row.tournament_id}`,
    matchId: null,
    tournamentId: row.tournament_id ?? null,
    status: 'tournament',
    variant: 'tournament',
    publishedAt: row.created_at,
    title: row.title || '',
    summary: row.summary || '',
    content: row.content || '',
    heroScore: row.hero_score || '',
    visuals: {
      gameId: row.game_slug || null,
      gameLabel: oyunEtiketi(row.game_slug),
      gameColor: FEXT.accent,
      tier: normalizeTier(row.tier),
      tournamentName: row.tournament_name || 'Turnuva',
      turkish: false,
      teamA: { name: row.team_a_name, logo_url: row.team_a_logo },
      teamB: { name: row.team_b_name, logo_url: row.team_b_logo },
    },
    source: {},
  }
}

/**
 * news_articles maç satırını (sonuç haberi ya da önizleme) story şekline çevirir.
 * Görseller ve tahmin maçın kendisinden gelir; METİN yalnız yayımlanmış haberden.
 * Eskiden doğrudan açılan /news/match_<id> gerçek haberi hiç okumuyor, şablonla
 * "kritik roundlarda oyunu çevirdi" gibi uydurma metin kuruyordu (UX denetimi, 3 Kas).
 */
function mapMatchRowToStory(row, match) {
  const isPreview = row.variant === 'preview'
  return {
    id: `match_${match.id}`,
    matchId: match.id,
    tournamentId: match?.tournament?.id ?? match?.tournament_id ?? null,
    status: isPreview ? 'upcoming' : 'finished',
    variant: row.variant || 'close',
    publishedAt: row.created_at,
    title: row.title || '',
    summary: row.summary || '',
    content: row.content || '',
    heroScore: row.hero_score || '',
    visuals: buildStoryVisuals(match, isTurkishTeam),
    source: {
      predictionA: match.prediction_team_a,
      predictionB: match.prediction_team_b,
      veriYok: tahminVeriYok(match),
      verisizAdlar: verisizTakimAdlari(match),
      // Bitmiş maçta "Fextopus bildi / yanıldı" damgası için (önizlemede yok)
      fextopus: !isPreview && match.status === 'finished' ? fextopusSonucu(match) : null,
      upset: row.variant === 'upset',
    },
  }
}

function commentScore(voteState) {
  const up = Number(voteState?.up || 0)
  const down = Number(voteState?.down || 0)
  return up - down
}

function ScoutRankBadge({ score }) {
  const rank = getScoutRank(score)
  const emblem = getScoutEmblem(rank.icon)

  return (
    <span
      title={`${rank.label} (${rank.score})`}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 5,
        borderRadius: 999,
        padding: '2px 8px',
        border: `1px solid ${rank.border}`,
        background: rank.background,
        boxShadow: `0 0 14px ${rank.glow}`,
        color: rank.accent,
        fontSize: yazi(9),
        fontWeight: 800,
        letterSpacing: '.35px',
        textTransform: 'uppercase',
      }}
    >
      <span style={{
        width: 16,
        height: 16,
        borderRadius: '50%',
        display: 'grid',
        placeItems: 'center',
        background: 'rgba(0,0,0,.34)',
        border: `1px solid ${rank.border}`,
        color: '#fff',
        fontSize: yazi(9),
        lineHeight: 1,
      }}>
        {emblem}
      </span>
      <span style={{ color: rank.accent }}>{rank.badge}</span>
      <span style={{ color: 'var(--text-1)', opacity: 0.9 }}>#{rank.score}</span>
    </span>
  )
}

function AIProbabilityBar({ story }) {
  const predA = Number(story.source?.predictionA)
  const predB = Number(story.source?.predictionB)
  const gecerli = Number.isFinite(predA) && Number.isFinite(predB) && predA + predB > 0
  // Ekrana girince %50/%50'den hedefe kayar (UX P2 A2); kanca erken dönüşten önce
  const [cubukRef, pctA] = useAcilisGecisi(gecerli ? (predA / (predA + predB)) * 100 : NaN)
  if (!gecerli && story.source?.veriYok) {
    // S/A maçında geçmişi az takım: Fextopus bilerek tahmin yazmadı (utils/prediction.js)
    const adlar = story.source.verisizAdlar || []
    return (
      <section style={{ marginTop: 16, borderRadius: 16, border: '1px solid var(--line)', background: 'linear-gradient(145deg,var(--surface-2),var(--surface))', padding: 16 }}>
        <div style={{ fontSize: yazi(11), color: 'var(--text-2)', fontWeight: 800, display: 'flex', alignItems: 'center', gap: 6 }}>
          <FextopusIcon size={16} /> {VERI_YOK_METNI}
        </div>
        {adlar.length > 0 && (
          <div style={{ marginTop: 6, fontSize: 13, color: 'var(--text-3)', lineHeight: 1.5 }}>
            {adlar.join(' ve ')} için yeterli maç geçmişi yok; Fextopus bu maçta tahmin vermiyor.
          </div>
        )}
      </section>
    )
  }
  if (!gecerli) return null

  const pctB = 100 - pctA
  const hukum = story.source?.fextopus
  const teamA = story.visuals?.teamA || {}
  const teamB = story.visuals?.teamB || {}
  const uncertain = isUncertainPrediction(predA, predB)
  const aFavored = !uncertain && predA >= predB
  const bFavored = !uncertain && predB > predA

  return (
    <section style={{ marginTop: 16, borderRadius: 16, border: '1px solid var(--line)', background: 'linear-gradient(145deg,var(--surface-2),var(--surface))', padding: 16 }}>
      <div style={{ fontSize: yazi(11), color: 'var(--mavi-fg)', letterSpacing: 1, textTransform: 'uppercase', fontWeight: 800, marginBottom: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
        <FextopusIcon size={16} /> Fextopus Güç Dengesi
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, flex: '1 1 0' }}>
          <InitialsImage
            src={teamA.logo_url} alt={teamA.name || ''} name={teamA.name}
            width={26} height={26} borderRadius={7} objectFit='contain'
            style={{ background: 'var(--surface)', padding: 3, border: '1px solid var(--line)', flexShrink: 0 }}
          />
          {teamA.id ? (
            <Link to={`/team/${teamA.id}`} style={{ fontSize: 13, fontWeight: 700, color: aFavored ? 'var(--text-1)' : 'var(--text-4)', minWidth: 0, overflowWrap: 'break-word', lineHeight: 1.25, textDecoration: 'none' }}>
              {teamA.name}
            </Link>
          ) : (
            <span style={{ fontSize: 13, fontWeight: 700, color: aFavored ? 'var(--text-1)' : 'var(--text-4)', minWidth: 0, overflowWrap: 'break-word', lineHeight: 1.25 }}>
              {teamA.name}
            </span>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
          <span style={{ fontSize: 15, fontWeight: 800, fontVariantNumeric: 'tabular-nums', color: aFavored ? 'var(--success-fg)' : 'var(--text-3)' }}>{yuzde(pctA, 1)}</span>
          <span style={{ fontSize: yazi(11), color: 'var(--text-5)' }}>:</span>
          <span style={{ fontSize: 15, fontWeight: 800, fontVariantNumeric: 'tabular-nums', color: bFavored ? 'var(--success-fg)' : 'var(--text-3)' }}>{yuzde(pctB, 1)}</span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, flex: '1 1 0', justifyContent: 'flex-end' }}>
          {teamB.id ? (
            <Link to={`/team/${teamB.id}`} style={{ fontSize: 13, fontWeight: 700, color: bFavored ? 'var(--text-1)' : 'var(--text-4)', minWidth: 0, overflowWrap: 'break-word', lineHeight: 1.25, textAlign: 'right', textDecoration: 'none' }}>
              {teamB.name}
            </Link>
          ) : (
            <span style={{ fontSize: 13, fontWeight: 700, color: bFavored ? 'var(--text-1)' : 'var(--text-4)', minWidth: 0, overflowWrap: 'break-word', lineHeight: 1.25, textAlign: 'right' }}>
              {teamB.name}
            </span>
          )}
          <InitialsImage
            src={teamB.logo_url} alt={teamB.name || ''} name={teamB.name}
            width={26} height={26} borderRadius={7} objectFit='contain'
            style={{ background: 'var(--surface)', padding: 3, border: '1px solid var(--line)', flexShrink: 0 }}
          />
        </div>
      </div>

      <div ref={cubukRef} style={{ height: 10, borderRadius: 999, overflow: 'hidden', display: 'flex', background: 'var(--surface)' }}>
        <div style={{ width: `${pctA}%`, background: aFavored ? 'linear-gradient(90deg,#8B3AA0,#DF4888)' : 'linear-gradient(90deg,var(--text-6),var(--text-5))' }} />
        <div style={{ flex: 1, background: bFavored ? 'linear-gradient(270deg,#1d4ed8,#60a5fa)' : 'linear-gradient(270deg,var(--line),var(--text-6))' }} />
      </div>

      <div style={{ marginTop: 6, fontSize: yazi(11), color: 'var(--text-5)', textAlign: 'center' }}>
        {uncertain ? 'Fextopus iki takımı başa baş görüyor' : 'Fextopus öngörüsü: favori tarafın rengi vurgulanır'}
      </div>

      {/* Bitmiş maç: damga gibi basılan sonuç (UX P2 A3). Başa baş tahminde yok. */}
      {hukum && !hukum.belirsiz && (
        <div style={{ marginTop: 12, display: 'flex', justifyContent: 'center' }}>
          <Damga aci={-4} gecikme={500}>
            <span style={{
              display: 'inline-flex', alignItems: 'center', gap: 7, padding: '5px 13px', borderRadius: 8,
              border: `2px solid ${hukum.bildi ? 'var(--success-fg)' : 'var(--danger-fg)'}`,
              color: hukum.bildi ? 'var(--success-fg)' : 'var(--danger-fg)',
              background: hukum.bildi ? 'rgba(70,182,88,.10)' : 'rgba(255,70,85,.08)',
              fontSize: 12, fontWeight: 900, letterSpacing: '1.1px', textTransform: 'uppercase',
            }}>
              {hukum.bildi ? <Check size={15} strokeWidth={3} /> : <XIcon size={15} strokeWidth={3} />}
              {hukum.bildi ? 'Fextopus bildi' : 'Fextopus yanıldı'}
            </span>
          </Damga>
        </div>
      )}
    </section>
  )
}

function TrustLayer({ story, onReport, liked, likeCount, onToggleLike }) {
  const isTransfer = story?.variant === 'transfer' || story?.status === 'transfer'
  // 22 Eyl'den beri transfer PandaScore kadro farkından geliyor; Liquipedia'lı eski
  // haberlerde atıf kalmak ZORUNDA. Kaynağı bilinmeyen eski haber Liquipedia sayılır.
  const pandascoreTransfer = isTransfer && String(story?.source?.kaynak || '').startsWith('pandascore')
  return (
    <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px dashed var(--line)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
      <span style={{ fontSize: 12, color: 'var(--text-3)' }}>
        {pandascoreTransfer
          ? 'Kadro verisi PandaScore kaynaklıdır; haber otomatik üretildi.'
          : isTransfer
          ? <>Transfer verisi <a href="https://liquipedia.net" target="_blank" rel="noopener noreferrer" style={{ color: 'var(--text-3)', textDecoration: 'underline' }}>Liquipedia</a> kaynaklıdır; haber otomatik üretildi.</>
          : 'PandaScore verileriyle otomatik üretilmiştir.'}
      </span>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <LikeButton liked={liked} count={likeCount} onToggle={onToggleLike} />
        <ShareButton path={`/news/${buildNewsSlug(story)}`} title={story.title} />
        <button
          onClick={() => onReport(story)}
          style={{ border: '1px solid var(--text-6)', background: 'var(--surface)', color: 'var(--text-1)', borderRadius: 8, padding: '9px 12px', minHeight: 38, fontSize: 12, cursor: 'pointer' }}
        >
          Hata Bildir
        </button>
      </div>
    </div>
  )
}

/**
 * Haftalık özetin maç listesi: ekler.maclar (+ gelecek) sırasıyla, her satır maç
 * sayfasına link. Liste veriden gelir; haber metni bunu tekrar etmez.
 * Türk takımı tek kaynaktan (turk_takimlar görünümü), ad listesinden değil.
 */
function WeeklyMatchList({ story }) {
  const ekler = story.ekler || {}
  const sonucIds = useMemo(() => (Array.isArray(ekler.maclar) ? ekler.maclar : []), [ekler.maclar])
  const gelecekIds = useMemo(() => (Array.isArray(ekler.gelecek) ? ekler.gelecek : []), [ekler.gelecek])
  const [maclar, setMaclar] = useState(null)
  const [turk, setTurk] = useState(new Set())

  useEffect(() => {
    const ids = [...sonucIds, ...gelecekIds]
    if (!ids.length) return
    let cancelled = false
    ;(async () => {
      const { data, error } = await supabase
        .from('matches')
        .select(`id, scheduled_at, status, winner_id, team_a_id, team_b_id, team_a_score, team_b_score,
          prediction_team_a, prediction_team_b,
          team_a:teams!matches_team_a_id_fkey(id,name,acronym,logo_url),
          team_b:teams!matches_team_b_id_fkey(id,name,acronym,logo_url),
          tournament:tournaments(name,league_name,event_name), game:games(slug)`)
        .in('id', ids)
      if (error) { console.warn('Haftalık maç listesi okunamadı:', error.message); return }
      const takimIds = [...new Set((data || []).flatMap(m => [m.team_a_id, m.team_b_id]).filter(Boolean))]
      const { data: tr, error: trErr } = await supabase.from('turk_takimlar').select('team_id').in('team_id', takimIds)
      if (trErr) console.warn('turk_takimlar okunamadı:', trErr.message)
      if (!cancelled) {
        setMaclar(new Map((data || []).map(m => [m.id, m])))
        setTurk(new Set((tr || []).map(r => r.team_id)))
      }
    })()
    return () => { cancelled = true }
  }, [sonucIds, gelecekIds])

  if (!sonucIds.length && !gelecekIds.length) return null
  const surpriz = story.variant === 'surprizler'
  const bolumler = [
    { baslik: surpriz ? "Fextopus'u yanıltan maçlar" : 'Haftanın öne çıkan maçları', ids: sonucIds },
    { baslik: 'Gelecek hafta', ids: gelecekIds },
  ].filter(b => b.ids.length)

  return (
    <section style={{ marginTop: 16, borderRadius: 16, border: '1px solid var(--surface-2)', background: 'var(--surface)', padding: 16 }}>
      {bolumler.map(b => (
        <div key={b.baslik} style={{ marginBottom: 14 }}>
          <div style={{ fontSize: yazi(11), color: 'var(--accent-fg)', letterSpacing: 1, textTransform: 'uppercase', fontWeight: 800, marginBottom: 10 }}>
            {b.baslik}
          </div>
          {maclar === null
            ? <div style={{ fontSize: 13, color: 'var(--text-3)' }}>Maçlar yükleniyor...</div>
            : (
              <div style={{ display: 'grid', gap: 8 }}>
                {b.ids.map(id => maclar.get(id)).filter(Boolean).map(m => (
                  <WeeklyMatchRow key={m.id} m={m} turk={turk} surpriz={surpriz} />
                ))}
              </div>
            )}
        </div>
      ))}
    </section>
  )
}

function WeeklyMatchRow({ m, turk, surpriz }) {
  const bitti = m.status === 'finished' && m.winner_id
  const pa = Number(m.prediction_team_a), pb = Number(m.prediction_team_b)
  const tahmin = Number.isFinite(pa) && Number.isFinite(pb) && pa + pb > 0
  const favA = tahmin && pa >= pb
  const favP = tahmin ? Math.round((Math.max(pa, pb) / (pa + pb)) * 100) : null
  const fav = tahmin ? (favA ? m.team_a : m.team_b) : null
  const dogru = bitti && tahmin ? m.winner_id === (favA ? m.team_a_id : m.team_b_id) : null
  // Türk takımının sonucu satır kenarının rengini belirler (derbide nötr)
  const trA = turk.has(m.team_a_id), trB = turk.has(m.team_b_id)
  let kenar = 'var(--line)'
  if (!surpriz && bitti && trA !== trB) {
    const trKazandi = m.winner_id === (trA ? m.team_a_id : m.team_b_id)
    kenar = trKazandi ? 'rgba(64,196,110,.55)' : 'rgba(255,70,85,.5)'
  }
  const t = m.tournament || {}
  const turnuva = [t.event_name && t.league_name && !t.event_name.toLowerCase().startsWith(t.league_name.toLowerCase()) ? `${t.league_name} ${t.event_name}` : (t.event_name || t.league_name), t.name]
    .filter(Boolean).join(' · ')
  const saat = new Date(m.scheduled_at).toLocaleString('tr-TR', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
  const takim = (tm, tr, kazandi) => (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0, fontWeight: kazandi ? 800 : 600, color: kazandi || !bitti ? 'var(--text-1)' : 'var(--text-3)' }}>
      <InitialsImage src={tm?.logo_url} name={tm?.name} width={20} height={20} borderRadius={5} objectFit='contain' />
      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{tm?.name}</span>
      {tr && <span style={{ fontSize: yazi(9), fontWeight: 800, color: 'var(--danger-fg)' }}>TR</span>}
    </span>
  )
  return (
    <Link
      to={`/match/${m.id}`}
      style={{ display: 'grid', gap: 4, padding: '10px 12px', borderRadius: 10, border: `1px solid ${kenar}`, background: 'var(--surface)', color: 'var(--text-1)', textDecoration: 'none' }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 13 }}>
        <div style={{ flex: 1, minWidth: 0, display: 'flex', justifyContent: 'flex-end' }}>{takim(m.team_a, trA, bitti && m.winner_id === m.team_a_id)}</div>
        <div style={{ fontWeight: 900, fontVariantNumeric: 'tabular-nums', minWidth: 54, textAlign: 'center' }}>
          {bitti ? `${m.team_a_score ?? '-'} - ${m.team_b_score ?? '-'}` : saat}
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>{takim(m.team_b, trB, bitti && m.winner_id === m.team_b_id)}</div>
      </div>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: yazi(11), color: 'var(--text-3)', flexWrap: 'wrap' }}>
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }}>{turnuva}</span>
        {fav && (
          <span style={{ color: dogru === false ? 'var(--danger-fg)' : dogru ? 'var(--accent-fg)' : 'var(--text-3)', whiteSpace: 'nowrap' }}>
            {favP === 50 && !bitti
              ? 'Fextopus: başa baş'
              : `Fextopus: ${fav.acronym || fav.name} %${favP}${dogru === true ? ' · bildi' : dogru === false ? ' · yanıldı' : ''}`}
          </span>
        )}
      </div>
    </Link>
  )
}

/** Haber → ilgili takım/maç/turnuva sayfalarına iç link (UX + SEO tarama derinliği). */
function RelatedLinks({ story }) {
  const v = story.visuals || {}
  const isMatch = story.status === 'finished' || story.status === 'upcoming'
  const chips = []
  if (v.teamA?.id) chips.push({ key: 'ta', to: `/team/${v.teamA.id}`, label: v.teamA.name, logo: v.teamA.logo_url })
  if (v.teamB?.id) chips.push({ key: 'tb', to: `/team/${v.teamB.id}`, label: v.teamB.name, logo: v.teamB.logo_url })
  if (story.player?.id) chips.push({ key: 'p', to: `/player/${story.player.id}`, label: story.player.name || 'Oyuncu', icon: 'player' })
  if (isMatch && story.matchId) chips.push({ key: 'm', to: `/match/${story.matchId}`, label: 'Maç Detayı', icon: 'match' })
  if (story.tournamentId) chips.push({ key: 'to', to: `/tournament/${story.tournamentId}`, label: v.tournamentName || 'Turnuva', icon: 'trophy' })
  // Türk takımı haberi → merkez sayfa (haberin ömrü kısa, sayfa her haberden link alarak büyür)
  if (v.turkish) chips.push({ key: 'tr', to: '/turk-takimlari', label: 'Türk Takımları', icon: 'turk' })
  if (!chips.length) return null

  return (
    <section style={{ marginTop: 16, borderRadius: 16, border: '1px solid var(--surface-2)', background: 'var(--surface)', padding: 16 }}>
      <div style={{ fontSize: yazi(11), color: 'var(--accent-fg)', letterSpacing: 1, textTransform: 'uppercase', fontWeight: 800, marginBottom: 10 }}>
        Bağlantılı Sayfalar
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {chips.map(c => (
          <Link
            key={c.key}
            to={c.to}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 7, padding: '8px 12px', minHeight: 38, borderRadius: 10, border: '1px solid var(--line)', background: 'var(--surface)', color: 'var(--text-1)', fontSize: 13, fontWeight: 600, textDecoration: 'none' }}
            onMouseEnter={e => { e.currentTarget.style.borderColor = 'var(--accent-fg)' }}
            onMouseLeave={e => { e.currentTarget.style.borderColor = 'var(--line)' }}
          >
            {c.logo
              ? <InitialsImage src={c.logo} name={c.label} width={20} height={20} borderRadius={5} objectFit='contain' />
              : c.icon === 'match' ? <Swords size={15} /> : c.icon === 'player' ? <UserRound size={15} /> : c.icon === 'turk' ? <Flag size={15} /> : <Trophy size={15} />}
            <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 200 }}>{c.label}</span>
          </Link>
        ))}
      </div>
    </section>
  )
}

export default function NewsDetailPage() {
  const { newsId } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const { user, profile } = useAuth()
  const { requireAuth } = useUser()

  const [story, setStory] = useState(location.state?.story || null)
  const [liked, setLiked] = useState(false)
  const [likeCount, setLikeCount] = useState(0)
  const [, setMatchData] = useState(null)  // değer okunmuyor; yalnız setter kullanılıyor
  const [loading, setLoading] = useState(!location.state?.story)
  const [error, setError] = useState('')
  const [comments, setComments] = useState([])
  const [commentsLoading, setCommentsLoading] = useState(false)
  const [commentInput, setCommentInput] = useState('')
  const [replyTo, setReplyTo] = useState(null)      // yanıtlanan yorum id'si
  const [replyText, setReplyText] = useState('')
  const [commentWarning, setCommentWarning] = useState('')
  const [commentSuccess, setCommentSuccess] = useState('')
  const [commentSubmitting, setCommentSubmitting] = useState(false)
  const [votesByComment, setVotesByComment] = useState({})
  const [myVotes, setMyVotes] = useState({})
  const [forumFallback, setForumFallback] = useState(false)
  const [forumComingSoon, setForumComingSoon] = useState(false)
  const [votesFallback, setVotesFallback] = useState(false)
  const [votePulse, setVotePulse] = useState({ commentId: null, direction: 0, token: 0 })
  const [sortMode, setSortMode] = useState('best')
  const canInteract = !!user?.id

  // Yanıtları parent'a göre grupla (okuma sırası: eskiden yeniye)
  const repliesByParent = useMemo(() => {
    const map = {}
    for (const c of comments) {
      if (!c.parent_id) continue
      if (!map[c.parent_id]) map[c.parent_id] = []
      map[c.parent_id].push(c)
    }
    for (const k of Object.keys(map)) {
      map[k].sort((a, b) => new Date(a.created_at || 0) - new Date(b.created_at || 0))
    }
    return map
  }, [comments])

  const rankedComments = useMemo(() => {
    const list = comments.filter(c => !c.parent_id)  // sadece üst-seviye
    if (sortMode === 'newest') {
      list.sort((left, right) => {
        const lTs = new Date(left.created_at || 0).getTime()
        const rTs = new Date(right.created_at || 0).getTime()
        return rTs - lTs
      })
    } else {
      list.sort((left, right) => {
        const lVotes = votesByComment[left.id] || { up: 0, down: 0 }
        const rVotes = votesByComment[right.id] || { up: 0, down: 0 }

        const lScore = commentScore(lVotes)
        const rScore = commentScore(rVotes)
        if (rScore !== lScore) return rScore - lScore

        const lTotal = Number(lVotes.up || 0) + Number(lVotes.down || 0)
        const rTotal = Number(rVotes.up || 0) + Number(rVotes.down || 0)
        if (rTotal !== lTotal) return rTotal - lTotal

        const lTs = new Date(left.created_at || 0).getTime()
        const rTs = new Date(right.created_at || 0).getTime()
        return rTs - lTs
      })
    }
    return list
  }, [comments, votesByComment, sortMode])

  const topCommentId = rankedComments[0]?.id || null

  function triggerVotePulse(commentId, direction) {
    const token = Date.now()
    setVotePulse({ commentId, direction, token })
    window.setTimeout(() => {
      setVotePulse(prev => (prev.token === token ? { commentId: null, direction: 0, token: 0 } : prev))
    }, 260)
  }

  const applyLocalVoteDelta = useCallback((commentId, previousVote, nextVote) => {
    setVotesByComment(prev => {
      const base = prev[commentId] || { up: 0, down: 0 }
      const next = { ...base }

      if (previousVote === 1) next.up = Math.max(0, next.up - 1)
      if (previousVote === -1) next.down = Math.max(0, next.down - 1)

      if (nextVote === 1) next.up += 1
      if (nextVote === -1) next.down += 1

      return { ...prev, [commentId]: next }
    })
  }, [])

  const applyLocalScoutDelta = useCallback((authorUserId, delta) => {
    if (!authorUserId || !delta) return

    setComments(prev => prev.map(comment => {
      if (comment.user_id !== authorUserId) return comment
      return {
        ...comment,
        authorScoutScore: normalizeScoutScore(comment.authorScoutScore) + delta,
      }
    }))
  }, [])

  const loadForum = useCallback(async (currentNewsId) => {
    if (!currentNewsId) {
      setComments([])
      setVotesByComment({})
      setMyVotes({})
      return
    }

    setCommentsLoading(true)
    setCommentWarning('')
    setCommentSuccess('')

    try {
      const hasCommentsTable = await checkTable('news_comments')
      if (!hasCommentsTable) {
        setForumComingSoon(true)
        setForumFallback(false)
        setVotesFallback(false)
        setComments([])
        setVotesByComment({})
        setMyVotes({})
        return
      }

      setForumComingSoon(false)

      const { data: commentRows, error: commentsErr } = await supabase
        .from('news_comments')
        .select('id,news_id,user_id,content,created_at,parent_id')
        .eq('news_id', currentNewsId)
        .order('created_at', { ascending: false })

      if (commentsErr) {
        if (isMissingTableError(commentsErr, 'news_comments')) {
          TABLE_EXISTS_CACHE.set('news_comments', false)
          setForumComingSoon(true)
          setForumFallback(false)
          setComments([])
          setVotesByComment({})
          setMyVotes({})
          return
        }
        throw commentsErr
      }

      setForumFallback(false)
      const mappedComments = (commentRows || []).map(row => ({
        ...row,
        comment_text: row.content ?? '',
      }))

      const authorIds = [...new Set(mappedComments.map(row => row.user_id).filter(Boolean))]
      let profilesById = new Map()
      if (authorIds.length) {
        const { data: profileRows, error: profileError } = await supabase
          .from('profiles_public')
          .select('id,username,scout_score,avatar_url,favorite_team_id,show_team_badge')
          .in('id', authorIds)

        if (!profileError) {
          profilesById = new Map((profileRows || []).map(row => [row.id, row]))
        }
      }

      // Rozet gösteren yazarların favori takım logolarını çek (tercih: show_team_badge)
      const badgeTeamIds = [...new Set(
        Array.from(profilesById.values())
          .filter(p => p.show_team_badge !== false && p.favorite_team_id)
          .map(p => p.favorite_team_id)
      )]
      let teamsById = new Map()
      if (badgeTeamIds.length) {
        const { data: teamRows } = await supabase.from('teams').select('id,name,logo_url').in('id', badgeTeamIds)
        teamsById = new Map((teamRows || []).map(t => [t.id, t]))
      }

      const enrichedComments = mappedComments.map(row => {
        const authorProfile = row.user_id ? profilesById.get(row.user_id) : null
        const isMe = row.user_id === user?.id
        // Yazarı hesabını silmişse user_id NULL'dır (backend/sql/hesap_silme.sql).
        const fallbackName = !row.user_id ? 'Silinmiş hesap' : (isMe ? (getEsportsName(profile) || 'Sen') : 'Topluluk')
        const fallbackScore = isMe ? normalizeScoutScore(profile?.scout_score) : 0
        const badgeTeam = authorProfile && authorProfile.show_team_badge !== false && authorProfile.favorite_team_id
          ? teamsById.get(authorProfile.favorite_team_id)
          : null

        return {
          ...row,
          author: authorProfile ? getEsportsName(authorProfile) : fallbackName,
          authorScoutScore: normalizeScoutScore(authorProfile?.scout_score ?? fallbackScore),
          authorAvatarUrl: authorProfile?.avatar_url ?? null,
          authorTeamLogo: badgeTeam?.logo_url ?? null,
          authorTeamName: badgeTeam?.name ?? null,
        }
      })

      setComments(enrichedComments)

      const commentIds = enrichedComments.map(row => row.id)
      if (!commentIds.length) {
        setVotesByComment({})
        setMyVotes({})
        return
      }

      const hasVotesTable = await checkTable('news_comment_votes')
      if (!hasVotesTable) {
        setVotesFallback(true)
        const emptyVotes = {}
        for (const commentId of commentIds) emptyVotes[commentId] = { up: 0, down: 0 }
        setVotesByComment(emptyVotes)
        setMyVotes({})
        return
      }

      // Sayılar herkese açık görünümden; tablo yalnız kendi oyunu döner (site_sertlestirme.sql).
      const [{ data: countRows, error: countsErr }, { data: voteRows, error: votesErr }] = await Promise.all([
        supabase
          .from('news_comment_vote_counts')
          .select('comment_id,up,down')
          .in('comment_id', commentIds),
        user?.id
          ? supabase
            .from('news_comment_votes')
            .select('comment_id,vote_type')
            .eq('user_id', user.id)
            .in('comment_id', commentIds)
          : Promise.resolve({ data: [], error: null }),
      ])
      if (countsErr) throw countsErr

      if (votesErr) {
        if (isMissingTableError(votesErr, 'news_comment_votes')) {
          TABLE_EXISTS_CACHE.set('news_comment_votes', false)
          setVotesFallback(true)
          const emptyVotes = {}
          for (const commentId of commentIds) emptyVotes[commentId] = { up: 0, down: 0 }
          setVotesByComment(emptyVotes)
          setMyVotes({})
          return
        }
        throw votesErr
      }

      setVotesFallback(false)
      const byComment = {}
      const mine = {}
      for (const commentId of commentIds) byComment[commentId] = { up: 0, down: 0 }

      for (const countRow of (countRows || [])) {
        byComment[countRow.comment_id] = { up: countRow.up || 0, down: countRow.down || 0 }
      }
      for (const voteRow of (voteRows || [])) mine[voteRow.comment_id] = voteRow.vote_type

      setVotesByComment(byComment)
      setMyVotes(mine)
    } catch (forumErr) {
      console.error('forum load error:', forumErr?.message || forumErr)
      setCommentWarning('Yorumlar yüklenemedi.')
      setComments([])
      setVotesByComment({})
      setMyVotes({})
    } finally {
      setCommentsLoading(false)
    }
  }, [profile?.scout_score, profile?.username, user?.id])

  useEffect(() => {
    let cancelled = false

    async function loadFromSource() {
      const ref = parseNewsRef(newsId)

      // ── Transfer haberi: maç yok, news_articles'tan uuid ile yükle ──
      if (ref.type === 'transfer') {
        setLoading(true)
        setError('')
        try {
          const { data: art, error: artErr } = await supabase
            .from('news_articles')
            .select('*')
            .eq('id', ref.id)
            .maybeSingle()
          if (artErr) throw artErr
          if (!art) throw new KullaniciHatasi('Haber bulunamadı.')
          await turkTakimlariYukle()
          const transferStory = mapTransferRowToStory(art)
          if (!cancelled) {
            setStory(transferStory)
            await loadForum(transferStory.id)
          }
        } catch (err) {
          console.error('Transfer haberi:', err?.message || err)
          if (!cancelled) setError(hataMetni(err, 'Transfer haberi yüklenemedi.'))
        } finally {
          if (!cancelled) setLoading(false)
        }
        return
      }

      // ── Haftalık özet: maç yok, news_articles'tan uuid ile yükle ──
      if (ref.type === 'haftalik') {
        setLoading(true)
        setError('')
        try {
          const { data: art, error: artErr } = await supabase
            .from('news_articles')
            .select('*')
            .eq('id', ref.id)
            .maybeSingle()
          if (artErr) throw artErr
          if (!art) throw new KullaniciHatasi('Haftalık özet bulunamadı.')
          const weeklyStory = mapWeeklyRowToStory(art)
          if (!cancelled) {
            setStory(weeklyStory)
            await loadForum(weeklyStory.id)
          }
        } catch (err) {
          console.error('Haftalık özet:', err?.message || err)
          if (!cancelled) setError(hataMetni(err, 'Haftalık özet yüklenemedi.'))
        } finally {
          if (!cancelled) setLoading(false)
        }
        return
      }

      // ── Turnuva recap: maç yok, news_articles'tan tournament_id ile yükle ──
      if (ref.type === 'tournament') {
        setLoading(true)
        setError('')
        try {
          const { data: art, error: artErr } = await supabase
            .from('news_articles')
            .select('*')
            .eq('content_type', 'tournament')
            .eq('tournament_id', ref.id)
            .order('created_at', { ascending: false })
            .limit(1)
            .maybeSingle()
          if (artErr) throw artErr
          if (!art) throw new KullaniciHatasi('Turnuva özeti bulunamadı.')
          const tournamentStory = mapTournamentRowToStory(art)
          if (!cancelled) {
            setStory(tournamentStory)
            await loadForum(tournamentStory.id)
          }
        } catch (err) {
          console.error('Turnuva özeti:', err?.message || err)
          if (!cancelled) setError(hataMetni(err, 'Turnuva özeti yüklenemedi.'))
        } finally {
          if (!cancelled) setLoading(false)
        }
        return
      }

      const matchId = ref.id
      if (!matchId) {
        setError('Geçerli bir haber kimliği bulunamadı.')
        setLoading(false)
        return
      }

      setLoading(true)
      setError('')

      try {
        const commonSelect = `
          id, scheduled_at, status, winner_id,
          team_a_id, team_b_id, team_a_score, team_b_score,
          prediction_team_a, prediction_team_b, tahmin_verisiz_takimlar,
          team_a:teams!matches_team_a_id_fkey(id,name,logo_url),
          team_b:teams!matches_team_b_id_fkey(id,name,logo_url),
          tournament:tournaments(id,name,tier,league_name,event_name,display_name,region),
          game:games(id,name,slug)
        `

        const { data: match, error: matchErr } = await supabase
          .from('matches')
          .select(commonSelect)
          .eq('id', matchId)
          .maybeSingle()

        if (matchErr) throw matchErr
        if (!match) throw new KullaniciHatasi('Haber bulunamadı.')

        // Bitmiş maçta sonuç haberi önizlemeden önce gelir; ikisi de yoksa haber yok.
        const { data: articleRows, error: articleErr } = await supabase
          .from('news_articles')
          .select('id,title,summary,content,variant,created_at,hero_score')
          .eq('match_id', matchId)
          .order('created_at', { ascending: false })
          .limit(4)
        if (articleErr) throw articleErr
        const article = (articleRows || []).find(r => r.variant !== 'preview') || (articleRows || [])[0]
        if (!article) {
          // Bu maç için yazılmış haber yok: uydurma metin yerine maç sayfası.
          if (!cancelled) navigate(`/match/${matchId}`, { replace: true })
          return
        }

        await turkTakimlariYukle()
        const generated = mapMatchRowToStory(article, match)

        const tournamentId = Number(match?.tournament?.id ?? match?.tournament_id)
        let realtimeTournament = null
        if (Number.isFinite(tournamentId)) {
          const { data: tournamentRow, error: tournamentErr } = await supabase
            .from('tournaments')
            .select('id,name,tier,league_name,event_name,display_name,region')
            .eq('id', tournamentId)
            .maybeSingle()

          if (!tournamentErr && tournamentRow) {
            realtimeTournament = tournamentRow
          }
        }

        const storyWithRealtimeTier = {
          ...generated,
          // RelatedLinks'in turnuva bağlantısı bunu bekliyordu ama hiç doldurulmuyordu
          tournamentId: Number.isFinite(tournamentId) ? tournamentId : null,
          visuals: {
            ...generated.visuals,
            tier: normalizeTier(realtimeTournament?.tier ?? generated?.visuals?.tier),
            // Tam ad (lig + etkinlik + aşama): tournaments.name tek başına yalnız aşama ("Group Stage")
            tournamentName: realtimeTournament
              ? cleanDisplayName(tournamentDisplayName(realtimeTournament, { game: generated?.visuals?.gameId })) || 'Ana Sahne'
              : cleanDisplayName(generated?.visuals?.tournamentName || 'Ana Sahne') || 'Ana Sahne',
          },
        }

        const matchWithRealtimeTournament = realtimeTournament
          ? {
              ...match,
              tournament: {
                ...(match?.tournament || {}),
                ...realtimeTournament,
                name: cleanDisplayName(realtimeTournament?.name || match?.tournament?.name || '') || match?.tournament?.name,
              },
            }
          : match

        if (!cancelled) {
          setMatchData(matchWithRealtimeTournament)
          setStory(storyWithRealtimeTier)
          await loadForum(storyWithRealtimeTier.id)
        }
      } catch (err) {
        console.error('Haber detayı:', err?.message || err)
        if (!cancelled) {
          setError(hataMetni(err, 'Haber detayları yüklenemedi.'))
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    }

    loadFromSource()
    return () => { cancelled = true }
  }, [loadForum, newsId, navigate])

  // ── Realtime forum: başkalarının yorumları anında görünür ──
  useEffect(() => {
    if (!story?.id || forumComingSoon) return

    const enrichRealtimeRow = async (row) => {
      let author = 'Topluluk'
      let authorScoutScore = 0
      let authorAvatarUrl = null
      let authorTeamLogo = null
      let authorTeamName = null
      if (row.user_id) {
        const { data: prof } = await supabase
          .from('profiles_public')
          .select('username,scout_score,avatar_url,favorite_team_id,show_team_badge')
          .eq('id', row.user_id)
          .maybeSingle()
        if (prof) {
          author = getEsportsName(prof) || author
          authorScoutScore = normalizeScoutScore(prof.scout_score)
          authorAvatarUrl = prof.avatar_url ?? null
          if (prof.show_team_badge !== false && prof.favorite_team_id) {
            const { data: team } = await supabase.from('teams').select('name,logo_url').eq('id', prof.favorite_team_id).maybeSingle()
            if (team) { authorTeamLogo = team.logo_url ?? null; authorTeamName = team.name ?? null }
          }
        }
      }
      return { ...row, comment_text: row.content ?? '', author, authorScoutScore, authorAvatarUrl, authorTeamLogo, authorTeamName }
    }

    const unsubscribe = subscribeToNewsComments(story.id, {
      onInsert: async (row) => {
        // Kendi optimistic eklediğim yorum zaten listede → enrich için fetch yapma
        const enriched = await enrichRealtimeRow(row)
        setComments(prev =>
          prev.some(c => String(c.id) === String(enriched.id)) ? prev : [enriched, ...prev]
        )
      },
      onDelete: (row) => {
        setComments(prev => prev.filter(c => String(c.id) !== String(row.id)))
      },
    })

    return unsubscribe
  }, [story?.id, forumComingSoon])

  // ── Beğeni: story değişince sayı + kullanıcının durumunu çek ──
  useEffect(() => {
    const sid = story?.id
    if (!sid) { setLiked(false); setLikeCount(0); return }
    let cancelled = false
    ;(async () => {
      // Sayı görünümden (news_likes yalnız sahibine açık)
      const { data: countRow } = await supabase
        .from('news_like_counts')
        .select('cnt')
        .eq('news_id', sid)
        .maybeSingle()
      if (!cancelled) setLikeCount(countRow?.cnt || 0)
      if (user?.id) {
        const { data } = await supabase
          .from('news_likes')
          .select('id')
          .eq('news_id', sid)
          .eq('user_id', user.id)
          .maybeSingle()
        if (!cancelled) setLiked(!!data)
      } else if (!cancelled) {
        setLiked(false)
      }
    })()
    return () => { cancelled = true }
  }, [story?.id, user?.id])

  async function toggleLike() {
    if (!user?.id) { requireAuth(); return }  // giriş yoksa kayıt modalı aç
    const sid = story?.id
    if (!sid) return
    if (liked) {
      const { error } = await supabase.from('news_likes').delete().eq('news_id', sid).eq('user_id', user.id)
      if (!error) { setLiked(false); setLikeCount(c => Math.max(0, c - 1)) }
    } else {
      const { error } = await supabase.from('news_likes').insert({ news_id: sid, user_id: user.id })
      if (!error) { setLiked(true); setLikeCount(c => c + 1) }
    }
  }

  async function submitComment(e) {
    e.preventDefault()
    if (forumComingSoon) return
    const text = commentInput.trim()
    if (!text || !story?.id) return

    if (forumFallback) {
      const fallbackComment = {
        id: `local_${Date.now()}`,
        news_id: story.id,
        user_id: user?.id || null,
        comment_text: text,
        created_at: new Date().toISOString(),
        author: profile?.username || (user?.id ? 'Sen' : 'Misafir'),
        authorScoutScore: normalizeScoutScore(profile?.scout_score),
      }
      setComments(prev => [fallbackComment, ...prev])
      setCommentInput('')
      setCommentSuccess('Yorum yerel olarak eklendi.')
      setCommentWarning('')
      return
    }

    // Misafir DB'ye yazamaz (RLS/NOT NULL) — girişe yönlendir, insert deneme
    if (!canInteract) {
      setCommentWarning('Yorum yazmak için giriş yapmalısın.')
      setCommentSuccess('')
      return
    }

    setCommentSubmitting(true)
    setCommentWarning('')
    setCommentSuccess('')

    try {
      const { data, error: insertErr } = await supabase
        .from('news_comments')
        .insert({ news_id: story.id, user_id: user?.id || null, [COMMENT_CONTENT_COLUMN]: text })
        .select('id,news_id,user_id,content,created_at,parent_id')
        .single()

      if (insertErr) {
        if (isMissingTableError(insertErr, 'news_comments')) {
          TABLE_EXISTS_CACHE.set('news_comments', false)
          setForumComingSoon(true)
          setForumFallback(false)
          return
        }
        throw insertErr
      }

      if (data) {
        setComments(prev => [
          {
            ...data,
            comment_text: data.content ?? text,
            author: profile?.username || (user?.id ? 'Sen' : 'Misafir'),
            authorScoutScore: normalizeScoutScore(profile?.scout_score),
          },
          ...prev,
        ])
      } else {
        await loadForum(story.id)
      }
      setCommentInput('')
      setCommentSuccess('Yorum başarıyla gönderildi.')
    } catch (commentErr) {
      const issueType = classifyCommentInsertIssue(commentErr)
      const details = {
        issueType,
        code: commentErr?.code || null,
        message: commentErr?.message || String(commentErr),
        hint: commentErr?.hint || null,
      }
      console.error('submitComment error details:', details)
      setCommentWarning(explainCommentInsertError(commentErr))
      setCommentSuccess('')
    } finally {
      setCommentSubmitting(false)
    }
  }

  async function submitReply(parentId) {
    const text = replyText.trim()
    if (!text || !story?.id || forumComingSoon) return
    if (!canInteract && !forumFallback) {
      setCommentWarning('Yanıtlamak için giriş yapmalısın.')
      return
    }
    // Fallback (offline) modda yerel yanıt
    if (forumFallback || !canInteract) {
      setComments(prev => [...prev, {
        id: `local_${Date.now()}`, news_id: story.id, user_id: user?.id || null,
        parent_id: parentId, comment_text: text, created_at: new Date().toISOString(),
        author: getEsportsName(profile) || 'Sen', authorScoutScore: normalizeScoutScore(profile?.scout_score),
      }])
      setReplyTo(null); setReplyText('')
      return
    }
    try {
      const { data, error: insertErr } = await supabase
        .from('news_comments')
        .insert({ news_id: story.id, user_id: user.id, [COMMENT_CONTENT_COLUMN]: text, parent_id: parentId })
        .select('id,news_id,user_id,content,created_at,parent_id')
        .single()
      if (insertErr) throw insertErr
      if (data) {
        setComments(prev => [...prev, {
          ...data, comment_text: data.content ?? text,
          author: getEsportsName(profile) || 'Sen', authorScoutScore: normalizeScoutScore(profile?.scout_score),
        }])
      }
      setReplyTo(null); setReplyText('')
    } catch (err) {
      console.error('submitReply error:', err?.message || err)
      setCommentWarning('Yanıt gönderilemedi.')
    }
  }

  async function voteComment(commentId, direction) {
    if (!canInteract || !commentId || forumComingSoon) return

    const previousVote = myVotes[commentId] || 0
    const nextVote = previousVote === direction ? 0 : direction
    const commentRow = comments.find(comment => String(comment.id) === String(commentId))
    const authorUserId = commentRow?.user_id || null
    const scoutDelta = getScoutVoteDelta(previousVote, nextVote)

    if (forumFallback || votesFallback || String(commentId).startsWith('local_')) {
      setMyVotes(prev => ({ ...prev, [commentId]: nextVote }))
      applyLocalVoteDelta(commentId, previousVote, nextVote)
      if (authorUserId && authorUserId !== user?.id && scoutDelta !== 0) {
        applyLocalScoutDelta(authorUserId, scoutDelta)
      }
      return
    }

    try {
      const { error: deleteErr } = await supabase
        .from('news_comment_votes')
        .delete()
        .eq('comment_id', commentId)
        .eq('user_id', user.id)

      if (deleteErr) {
        if (isMissingTableError(deleteErr, 'news_comment_votes')) {
          TABLE_EXISTS_CACHE.set('news_comment_votes', false)
          setVotesFallback(true)
          setMyVotes(prev => ({ ...prev, [commentId]: nextVote }))
          applyLocalVoteDelta(commentId, previousVote, nextVote)
          return
        }
        throw deleteErr
      }

      if (nextVote !== 0) {
        const { error: insertErr } = await supabase
          .from('news_comment_votes')
          .insert({ comment_id: commentId, user_id: user.id, vote_type: nextVote })

        if (insertErr) {
          if (isMissingTableError(insertErr, 'news_comment_votes')) {
            TABLE_EXISTS_CACHE.set('news_comment_votes', false)
            setVotesFallback(true)
            setMyVotes(prev => ({ ...prev, [commentId]: nextVote }))
            applyLocalVoteDelta(commentId, previousVote, nextVote)
            return
          }
          throw insertErr
        }
      }

      setMyVotes(prev => ({ ...prev, [commentId]: nextVote }))
      applyLocalVoteDelta(commentId, previousVote, nextVote)
      if (authorUserId && authorUserId !== user?.id && scoutDelta !== 0) {
        applyLocalScoutDelta(authorUserId, scoutDelta)
      }
      // Optimistic update yeterli — tüm forum'u yeniden çekmeye gerek yok (flicker önlenir)
    } catch (voteErr) {
      console.error('voteComment error:', voteErr?.message || voteErr)
      setCommentWarning('Yorum oyu kaydedilemedi.')
    }
  }

  async function deleteComment(commentId) {
    if (!user?.id || !commentId) return
    setComments(prev => prev.filter(c => String(c.id) !== String(commentId)))
    try {
      const { error: deleteErr } = await supabase
        .from('news_comments')
        .delete()
        .eq('id', commentId)
        .eq('user_id', user.id)
      if (deleteErr) throw deleteErr
    } catch (err) {
      console.error('deleteComment error:', err?.message || err)
      setCommentWarning('Yorum silinemedi.')
      if (story?.id) await loadForum(story.id)
    }
  }

  async function reportStoryIssue(currentStory) {
    if (!currentStory) return
    const payload = {
      news_id: currentStory.id,
      match_id: currentStory.matchId,
      game_id: currentStory.visuals?.gameId,
      status: currentStory.status,
      title: currentStory.title,
    }

    try {
      const { error: insertErr } = await supabase.from('news_feedback').insert({
        news_id: currentStory.id,
        reported_by: null,
        payload,
      })

      if (insertErr) throw insertErr
      window.alert('Geri bildirimin alındı. Teşekkürler!')
    } catch {
      try {
        await navigator.clipboard.writeText(JSON.stringify(payload))
      } catch {
        // no-op
      }
      window.alert('Geri bildirim şu an gönderilemedi. Haber özeti panoya kopyalandı.')
    }
  }

  const explain = useMemo(() => {
    if (!story) return { classification: 'Gündem' }
    return storyExplainability(story)
  }, [story])

  if (loading) {
    return <div style={{ maxWidth: 1100, margin: '0 auto', padding: '24px 16px', color: 'var(--text-3)' }}>Haber detayı yükleniyor...</div>
  }

  if (error || !story) {
    return (
      <div style={{ maxWidth: 1100, margin: '0 auto', padding: '24px 16px', color: 'var(--text-1)' }}>
        <div style={{ marginBottom: 14, color: 'var(--danger-fg)' }}>{error || 'Haber bulunamadı.'}</div>
        <Link to='/news' style={{ color: 'var(--danger-fg)' }}>Haber akışına dön</Link>
      </div>
    )
  }

  return (
    // UX P2 A8: iskeletten içeriğe süzülerek geçiş
    <div className="content-in" style={{ minHeight: '100vh', background: 'var(--bg)', color: 'var(--text-1)' }}>
      <SeoHead
        title={story.title}
        description={story.summary || story.heroScore || ''}
        image={story.visuals?.teamA?.logo_url || story.visuals?.teamB?.logo_url || ''}
        type="article"
        schema={{
          '@context': 'https://schema.org',
          '@type': 'NewsArticle',
          headline: story.title,
          description: story.summary || story.heroScore || '',
          datePublished: story.publishedAt || undefined,
          dateModified: story.publishedAt || undefined,
          inLanguage: 'tr-TR',
          image: [story.visuals?.teamA?.logo_url, story.visuals?.teamB?.logo_url].filter(Boolean),
          author: { '@type': 'Organization', name: 'feXt', url: 'https://fextesports.com/' },
          publisher: {
            '@type': 'Organization', name: 'feXt',
            logo: { '@type': 'ImageObject', url: 'https://fextesports.com/icons/icon-512.png' },
          },
          mainEntityOfPage: typeof window !== 'undefined' ? window.location.href : 'https://fextesports.com/',
        }}
      />
      <div style={{ maxWidth: 1100, margin: '0 auto', padding: '22px 16px 48px' }}>
        <style>{`
          @keyframes voteUpPop {
            0% { transform: translateY(0) scale(1); }
            50% { transform: translateY(-2px) scale(1.06); }
            100% { transform: translateY(0) scale(1); }
          }
          @keyframes voteDownPop {
            0% { transform: translateY(0) scale(1); }
            50% { transform: translateY(2px) scale(1.06); }
            100% { transform: translateY(0) scale(1); }
          }
        `}</style>

        <Link to='/news' style={{ color: 'var(--accent-fg)', fontSize: 13, textDecoration: 'none', display: 'inline-block', padding: '12px 0', margin: '-12px 0' }}>← Haber akışına dön</Link>

        <section style={{ marginTop: 14, borderRadius: 20, border: '1px solid var(--line)', background: 'linear-gradient(145deg,var(--surface),var(--surface))', padding: 22 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
            <span style={{ fontSize: yazi(10), fontWeight: 800, color: 'var(--text-1)', padding: '4px 8px', borderRadius: 999, background: 'rgba(200,16,46,.18)', border: '1px solid rgba(200,16,46,.34)', textTransform: 'uppercase', letterSpacing: 1 }}>
              {story.status === 'haftalik' ? 'Haftalık Özet' : explain.classification}
            </span>
            <span style={{ fontSize: yazi(10), color: 'var(--text-1)', padding: '4px 8px', borderRadius: 999, background: `${story.visuals.gameColor}22`, border: `1px solid ${story.visuals.gameColor}55` }}>
              {story.visuals.gameLabel}
            </span>
            {story.visuals.tier && (
              <span style={{ fontSize: yazi(10), color: 'var(--text-3)', padding: '4px 8px', borderRadius: 999, border: '1px solid var(--line)' }}>
                Tier {story.visuals.tier}
              </span>
            )}
            <span style={{ marginLeft: 'auto', fontSize: yazi(11), color: 'var(--text-3)' }}>{fmtDate(story.publishedAt)}</span>
          </div>

          <div style={{ marginBottom: 14 }}>
            <NewsCover visuals={story.visuals} score={story.status === 'transfer' ? '➜' : story.status === 'tournament' ? '🏆' : scoreFromHero(story.heroScore)} height={220} />
          </div>
          <div style={{ marginBottom: 12 }}>
            <h1 style={{ margin: '0 0 8px', fontSize: 38, fontWeight: 800, lineHeight: 1.1, letterSpacing: '-0.3px', textAlign: 'left' }}>{story.title}</h1>
            <div style={{ fontSize: 18, fontWeight: 800, color: 'var(--text-2)' }}>{story.heroScore}</div>
          </div>

          <p style={{ margin: 0, color: 'var(--text-3)', lineHeight: 1.85, textAlign: 'left', fontSize: 15 }}>{story.summary}</p>

          {story.content && story.content !== story.summary && (
            <div style={{ marginTop: 18, paddingTop: 18, borderTop: '1px solid var(--surface-2)' }}>
              {story.content.split('\n\n').filter(para => para.trim()).map((para, idx) => (
                <p key={idx} style={{ margin: idx === 0 ? 0 : '14px 0 0', color: 'var(--text-3)', lineHeight: 1.85, textAlign: 'left', fontSize: 15 }}>
                  {para.trim()}
                </p>
              ))}
            </div>
          )}

          <TrustLayer story={story} onReport={reportStoryIssue} liked={liked} likeCount={likeCount} onToggleLike={toggleLike} />
        </section>

        {story.status === 'haftalik' && <WeeklyMatchList story={story} />}

        <AIProbabilityBar story={story} />

        <RelatedLinks story={story} />

        <section style={{ marginTop: 16, borderRadius: 16, border: '1px solid var(--surface-2)', background: 'var(--surface)', padding: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <div style={{ fontSize: yazi(11), color: 'var(--text-1)', letterSpacing: 1, textTransform: 'uppercase', fontWeight: 800 }}>
                Forum
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-3)' }}>{comments.length} yorum</div>
            </div>
            <div style={{ display: 'flex', gap: 4 }}>
              {[{ key: 'best', label: 'En İyi' }, { key: 'newest', label: 'En Yeni' }].map(({ key, label }) => (
                // Düğme 44 px yükseklikte dokunma alanı, görünen kapsül içteki span;
                // negatif kenar boşluğu satır yüksekliğini değiştirmez.
                <button
                  key={key}
                  type="button"
                  aria-pressed={sortMode === key}
                  onClick={() => setSortMode(key)}
                  style={{
                    padding: '10px 0', margin: '-10px 0', minHeight: 44,
                    background: 'none', border: 'none', cursor: 'pointer',
                    display: 'inline-flex', alignItems: 'center',
                  }}
                >
                  <span style={{
                    fontSize: yazi(10), fontWeight: 700, padding: '3px 10px', borderRadius: 999,
                    border: sortMode === key ? `1px solid ${FEXT.accent}` : '1px solid var(--line)',
                    background: sortMode === key ? FEXT.accentSoftBg : 'transparent',
                    color: sortMode === key ? FEXT.accentText : 'var(--text-4)',
                    letterSpacing: '.3px',
                  }}>{label}</span>
                </button>
              ))}
            </div>
          </div>

          {commentWarning && !forumComingSoon && (
            <div style={{ marginBottom: 10, borderRadius: 10, border: '1px solid rgba(221,182,109,.4)', background: 'rgba(221,182,109,.12)', color: 'var(--altin-fg)', padding: '8px 10px', fontSize: 12 }}>
              {commentWarning}
            </div>
          )}

          {commentSuccess && !forumComingSoon && (
            <div style={{ marginBottom: 10, borderRadius: 10, border: '1px solid rgba(70,182,88,.4)', background: 'rgba(70,182,88,.12)', color: 'var(--success-fg)', padding: '8px 10px', fontSize: 12 }}>
              {commentSuccess}
            </div>
          )}

          {forumComingSoon ? (
            <div style={{ border: '1px dashed var(--line)', borderRadius: 10, padding: '12px', color: 'var(--text-3)', fontSize: 12 }}>
              Yorumlar yakında.
            </div>
          ) : (
            <form onSubmit={submitComment} style={{ display: 'grid', gap: 8, marginBottom: 12 }}>
              <textarea
                value={commentInput}
                onChange={e => {
                  setCommentInput(e.target.value)
                  if (commentWarning) setCommentWarning('')
                  if (commentSuccess) setCommentSuccess('')
                }}
                placeholder='Maç analizi veya görüşünü yaz...'
                rows={3}
                style={{ resize: 'vertical', minHeight: 86, borderRadius: 10, border: '1px solid var(--line)', background: 'var(--surface)', color: 'var(--text-1)', padding: '10px 12px', fontSize: 13 }}
              />
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ fontSize: yazi(10), color: commentInput.length > 900 ? 'var(--danger-fg)' : 'var(--text-5)' }}>
                  {commentInput.length}/1000
                </span>
                <button
                  disabled={!commentInput.trim() || commentSubmitting || (!canInteract && !forumFallback)}
                  style={{ border: '1px solid var(--text-6)', background: 'var(--surface-2)', color: 'var(--text-1)', borderRadius: 8, padding: '8px 12px', fontSize: 12, cursor: (!canInteract && !forumFallback) ? 'not-allowed' : 'pointer', opacity: (!canInteract && !forumFallback) ? 0.5 : 1 }}
                >
                  {commentSubmitting ? 'Gönderiliyor...' : 'Yorumu Gönder'}
                </button>
              </div>
              {canInteract
                ? <div style={{ fontSize: yazi(11), color: 'var(--text-3)' }}>Yorumun hesabınla paylaşılır.</div>
                : <div style={{ fontSize: yazi(11), color: 'var(--text-3)' }}>
                    Yorum yazmak için{' '}
                    <Link to="/login" style={DOKUNMA_LINKI}>giriş yap</Link>
                    {' '}veya{' '}
                    <Link to="/register" style={DOKUNMA_LINKI}>kayıt ol</Link>.
                  </div>
              }
            </form>
          )}

          {commentsLoading && <div style={{ fontSize: 12, color: 'var(--text-3)' }}>Forum yükleniyor...</div>}
          {!commentsLoading && comments.length === 0 && (
            <div style={{ border: '1px dashed var(--line)', borderRadius: 10, padding: '12px', color: 'var(--text-3)', fontSize: 12 }}>
              Henüz yorum yok. İlk yorumu sen yaz.
            </div>
          )}

          {!commentsLoading && rankedComments.length > 0 && (
            <div style={{ display: 'grid', gap: 8 }}>
              {rankedComments.map(comment => {
                const voteState = votesByComment[comment.id] || { up: 0, down: 0 }
                const myVote = myVotes[comment.id] || 0
                const score = commentScore(voteState)
                const isTopComment = comment.id === topCommentId

                return (
                  <div key={comment.id} style={{ border: isTopComment ? '1px solid rgba(194,92,208,.42)' : '1px solid var(--line)', borderRadius: 12, background: isTopComment ? 'linear-gradient(145deg, rgba(194,92,208,.10), var(--surface))' : 'var(--surface)', padding: '10px 11px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 6 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, flexWrap: 'wrap' }}>
                        <InitialsImage
                          src={comment.authorAvatarUrl}
                          name={comment.author || 'Topluluk'}
                          width={28}
                          height={28}
                          borderRadius="50%"
                          objectFit="cover"
                          textScale={0.38}
                        />
                        <div style={{ fontSize: 12, color: 'var(--text-1)', fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{comment.author || 'Topluluk'}</div>
                        {comment.authorTeamLogo && (
                          <img src={comment.authorTeamLogo} alt={comment.authorTeamName || ''} title={comment.authorTeamName || ''}
                            style={{ width: 16, height: 16, borderRadius: 4, objectFit: 'contain', flexShrink: 0 }} />
                        )}
                        <ScoutRankBadge score={comment.authorScoutScore} />
                        {isTopComment && (
                          <span style={{ fontSize: yazi(10), fontWeight: 800, color: 'var(--accent-fg)', border: '1px solid rgba(194,92,208,.45)', background: 'rgba(194,92,208,.14)', borderRadius: 999, padding: '2px 8px', letterSpacing: '.4px' }}>
                            En İyi Yorum
                          </span>
                        )}
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                        <div style={{ fontSize: yazi(11), color: 'var(--text-4)' }}>{fmtDate(comment.created_at)}</div>
                        {user?.id && comment.user_id === user.id && (
                          <button
                            type="button"
                            onClick={() => deleteComment(comment.id)}
                            title="Yorumu sil"
                            style={{ background: 'none', border: 'none', color: 'var(--text-4)', cursor: 'pointer', fontSize: 13, padding: '0 2px', lineHeight: 1, display: 'flex', alignItems: 'center' }}
                            onMouseEnter={e => { e.currentTarget.style.color = '#ff6b6b' }}
                            onMouseLeave={e => { e.currentTarget.style.color = 'var(--text-4)' }}
                          ><XIcon size={14} /></button>
                        )}
                      </div>
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.55, color: 'var(--text-2)', marginBottom: 8 }}>{comment.comment_text}</div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <button
                        type='button'
                        onClick={() => {
                          triggerVotePulse(comment.id, 1)
                          voteComment(comment.id, 1)
                        }}
                        disabled={!canInteract}
                        style={{ border: myVote === 1 ? '1px solid #2f6846' : '1px solid var(--line)', background: myVote === 1 ? '#10281a' : 'var(--surface)', color: myVote === 1 ? '#8de3af' : 'var(--text-2)', borderRadius: 8, padding: '5px 8px', fontSize: 12, cursor: canInteract ? 'pointer' : 'not-allowed', animation: votePulse.commentId === comment.id && votePulse.direction === 1 ? 'voteUpPop .26s ease' : 'none' }}
                      >
                        ▲ {voteState.up || 0}
                      </button>
                      <button
                        type='button'
                        onClick={() => {
                          triggerVotePulse(comment.id, -1)
                          voteComment(comment.id, -1)
                        }}
                        disabled={!canInteract}
                        style={{ border: myVote === -1 ? '1px solid #7a3636' : '1px solid var(--line)', background: myVote === -1 ? '#2a1313' : 'var(--surface)', color: myVote === -1 ? '#ff9f9f' : 'var(--text-2)', borderRadius: 8, padding: '5px 8px', fontSize: 12, cursor: canInteract ? 'pointer' : 'not-allowed', animation: votePulse.commentId === comment.id && votePulse.direction === -1 ? 'voteDownPop .26s ease' : 'none' }}
                      >
                        ▼ {voteState.down || 0}
                      </button>
                      <span style={{ marginLeft: 4, fontSize: 12, color: 'var(--text-3)' }}>Skor: {score}</span>
                      {!forumComingSoon && (
                        <button
                          type="button"
                          onClick={() => { setReplyTo(replyTo === comment.id ? null : comment.id); setReplyText('') }}
                          style={{ marginLeft: 'auto', border: 'none', background: 'none', color: 'var(--mavi-fg)', fontSize: yazi(11), fontWeight: 700, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 4 }}
                        ><MessageSquare size={12} /> Yanıtla</button>
                      )}
                    </div>

                    {/* Inline yanıt input */}
                    {replyTo === comment.id && (
                      <div style={{ marginTop: 8, display: 'flex', gap: 6 }}>
                        <input
                          value={replyText}
                          onChange={e => setReplyText(e.target.value)}
                          onKeyDown={e => { if (e.key === 'Enter') submitReply(comment.id) }}
                          placeholder={`${comment.author || 'yoruma'} yanıt yaz...`}
                          autoFocus
                          style={{ flex: 1, background: 'var(--surface)', border: '1px solid var(--line)', borderRadius: 8, color: 'var(--text-1)', padding: '7px 10px', fontSize: 12 }}
                        />
                        <button type="button" onClick={() => submitReply(comment.id)} disabled={!replyText.trim()} style={{ border: '1px solid rgba(70,182,88,.45)', background: 'rgba(70,182,88,.15)', color: 'var(--success-fg)', borderRadius: 8, padding: '0 12px', fontSize: 12, fontWeight: 700, cursor: 'pointer' }}>Gönder</button>
                      </div>
                    )}

                    {/* Yanıtlar (iç içe) */}
                    {(repliesByParent[comment.id] || []).length > 0 && (
                      <div style={{ marginTop: 8, marginLeft: 14, paddingLeft: 10, borderLeft: '2px solid var(--line)', display: 'grid', gap: 6 }}>
                        {(repliesByParent[comment.id] || []).map(reply => (
                          <div key={reply.id} style={{ background: 'var(--surface)', border: '1px solid var(--surface-2)', borderRadius: 9, padding: '7px 9px' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                              <span style={{ fontSize: yazi(11), fontWeight: 700, color: 'var(--text-2)' }}>{reply.author || 'Topluluk'}</span>
                              {reply.authorTeamLogo && (
                                <img src={reply.authorTeamLogo} alt={reply.authorTeamName || ''} title={reply.authorTeamName || ''}
                                  style={{ width: 14, height: 14, borderRadius: 3, objectFit: 'contain', flexShrink: 0 }} />
                              )}
                              <ScoutRankBadge score={reply.authorScoutScore} />
                              <span style={{ fontSize: yazi(10), color: 'var(--text-4)', marginLeft: 'auto' }}>{fmtDate(reply.created_at)}</span>
                              {user?.id && reply.user_id === user.id && (
                                <button type="button" onClick={() => deleteComment(reply.id)} title="Yanıtı sil" style={{ background: 'none', border: 'none', color: 'var(--text-4)', cursor: 'pointer', display: 'inline-flex', alignItems: 'center' }}><XIcon size={12} /></button>
                              )}
                            </div>
                            <div style={{ fontSize: 12.5, lineHeight: 1.5, color: 'var(--text-2)' }}>{reply.comment_text}</div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
