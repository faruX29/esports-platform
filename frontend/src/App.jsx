/**
 * App.jsx — Router + Navbar + GameSelectorBar
 */
import { BrowserRouter as Router, Routes, Route, useLocation, useNavigate } from 'react-router-dom'
import { GameProvider, useGame, GAMES } from './context/GameContext'
import { useState, useRef, useEffect, useCallback, lazy, Suspense } from 'react'
import toast, { Toaster } from 'react-hot-toast'
import { UserProvider, useUser } from './context/UserContext'
import { AuthProvider } from './context/AuthContext'
import { Analytics } from '@vercel/analytics/react'
import { UYGULAMA } from './utils/platform'
import { useAuth } from './context/AuthContext'
import {
  supabase,
  buildMatchRealtimeNotification,
  buildManualTestNotification,
  subscribeToMatchesUpdates,
  requestBrowserNotificationPermission,
  triggerBrowserMatchNotification,
} from './supabaseClient'

import ProtectedRoute from './components/ProtectedRoute'
import ErrorBoundary from './components/ErrorBoundary'
import NavbarComponent from './components/Navbar'
import Footer from './components/Footer'
import AltGezinme, { useAltGezinme, ALT_GEZINME_YUKSEKLIK } from './components/AltGezinme'
import GameLogo, { GAME_ICON_PATHS } from './components/GameLogo'
import { FEXT, yazi } from './theme'
import { adDili } from './utils/dil'
import OyunRozeti from './components/OyunRozeti'
import FextopusIcon from './components/FextopusIcon'
import { tournamentDisplayName } from './utils/tournamentDisplay'
import { normalizeGameId } from './utils/gameUtils'
import { takimAra } from './utils/takimAra'
import YukleniyorFextopus from './components/YukleniyorFextopus'
import MacBasladiKarti from './components/MacBasladiKarti'
import { Home, CalendarDays, Trophy, BarChart3, Newspaper, Flag, Search, X as XIcon, Shield, User, ArrowRight, CornerDownLeft } from 'lucide-react'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const Matches = lazy(() => import('./pages/Matches'))
const MatchDetailPage = lazy(() => import('./pages/MatchDetailPage'))
const RankingsPage = lazy(() => import('./pages/RankingsPage'))
const StatsPage = lazy(() => import('./pages/StatsPage'))
const TeamPage = lazy(() => import('./pages/TeamPage'))
const TournamentPage = lazy(() => import('./pages/TournamentPage'))
const PlayersPage = lazy(() => import('./pages/PlayersPage'))
const PlayerPage = lazy(() => import('./pages/PlayerPage'))
const SearchPage = lazy(() => import('./pages/SearchPage'))
const ProfileSettings = lazy(() => import('./pages/ProfileSettings'))
const LoginPage = lazy(() => import('./pages/LoginPage'))
const RegisterPage = lazy(() => import('./pages/RegisterPage'))
const ForgotPasswordPage = lazy(() => import('./pages/ForgotPasswordPage'))
const ResetPasswordPage = lazy(() => import('./pages/ResetPasswordPage'))
const NewsPage = lazy(() => import('./pages/NewsPage'))
const NewsArchivePage = lazy(() => import('./pages/NewsArchivePage'))
const NewsDetailPage = lazy(() => import('./pages/NewsDetailPage'))
const TournamentsListPage = lazy(() => import('./pages/TournamentsListPage'))
const ScoutEnginePage = lazy(() => import('./pages/ScoutEnginePage'))
const LegalPage       = lazy(() => import('./pages/LegalPage'))
const TurkTakimlariPage = lazy(() => import('./pages/TurkTakimlariPage'))
const LigPage = lazy(() => import('./pages/LigPage'))
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'))

import './App.css'

/* ─── Nav linkleri (emoji yerine lucide ikon → "AI havası" kalkar; Navbar hover ekler) ── */
const NAV_LINKS = [
  { to: '/',         label: 'Ana Sayfa', end: true,  icon: Home },
  { to: '/matches',  label: 'Maçlar',    end: false, icon: CalendarDays },
  { to: '/tournaments', label: 'Turnuvalar', end: false, icon: Trophy },
  { to: '/rankings', label: 'Sıralama',  end: false, icon: BarChart3 },
  // Fextopus isabet sicili menüde görünsün (rapor 5 Kas, Adım 3). Alt gezinmede yok:
  // 6 öğe 320-375 px'te sıkışıyor (en fazla 5); telefonda hamburger menüde.
  { to: '/stats',    label: 'Fextopus',  end: false, icon: FextopusIcon },
  // NOT: '/players' listeleme sekmesi gizlendi — oyuncu istatistikleri seyrek olduğu
  // için sıralama/compare boş duruyordu. Oyuncu DETAY sayfaları (/player/:id) arama +
  // takım kadrosu + maç üzerinden erişilir kalır. İstatistik kapsamı büyüyünce geri açılır.
  { to: '/news',     label: 'Haberler',  end: false, icon: Newspaper },
  { to: '/turk-takimlari', label: 'Türk Takımları', end: false, icon: Flag },
  // Scout menüden kalktı (7 Ara): veri 21 Eylül'den donuk, sayfa boşalıyor; adres açık kalır.
]

/* Klavye kısayol simgesi platforma göre (Mac ⌘ / diğer Ctrl) */
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent || '')
/* Kısayol ipucu yalnız fare + klavyeli cihazda: telefonda "Ctrl K" anlamsızdı (mobil menü) */
const KISAYOL_IPUCU = typeof window !== 'undefined' && window.matchMedia?.('(hover: hover) and (pointer: fine)').matches

/* ─── NavSearch ─────────────────────────────────────────────────────────────── */
function NavSearch({ ustuneBin = false }) {
  const navigate                  = useNavigate()
  const location                  = useLocation()
  const [q,       setQ]           = useState('')
  const [focused, setFocused]     = useState(false)
  const [results, setResults]     = useState({ teams: [], players: [], tournaments: [] })
  const [loading, setLoading]     = useState(false)
  const inputRef                  = useRef(null)
  const dropdownRef               = useRef(null)
  const debounceRef               = useRef(null)

  // route değişince kapat
  useEffect(() => {
    setQ('')
    setResults({ teams: [], players: [], tournaments: [] })
    setFocused(false)
  }, [location.pathname])

  // Dropdown dışı tıklama → kapat
  useEffect(() => {
    function handleClick(e) {
      if (
        dropdownRef.current && !dropdownRef.current.contains(e.target) &&
        inputRef.current    && !inputRef.current.contains(e.target)
      ) setFocused(false)
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  // Keyboard shortcut: Ctrl+K / Cmd+K
  useEffect(() => {
    function handleKey(e) {
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault()
        inputRef.current?.focus()
      }
      if (e.key === 'Escape') {
        setFocused(false)
        inputRef.current?.blur()
      }
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [])

  async function fetchQuickResults(query) {
    if (query.trim().length < 2) {
      setResults({ teams: [], players: [], tournaments: [] })
      return
    }
    setLoading(true)
    try {
      // PostgREST .or() filtresinde virgul/parantez ayirac oldugu icin temizlenir;
      // aksi halde "a,b" gibi bir arama filtreyi bozup sorguyu patlatir.
      const q = query.replace(/[,()]/g, ' ').trim()

      const [takimlar, playerRes, tourRes] = await Promise.all([
        // Ad + kısaltma, sıra sunucuda (takim_ara, utils/takimAra.js): eskiden sırasız
        // limit 5'ti, "eternal" yazınca iki ana Eternal Fire hiç çıkmıyordu.
        takimAra(query, 5).catch(e => { console.error('NavSearch takimAra:', e?.message || e); return [] }),
        // Gercek isimle de aranabilsin (ayni gerekce: /search bakiyordu, bu bakmiyordu)
        supabase
          .from('players')
          .select('id, nickname, real_name, role, image_url')
          .or(`nickname.ilike.%${q}%,real_name.ilike.%${q}%`)
          .limit(4),
        supabase
          .from('tournaments')
          .select('id, name, tier, league_name, event_name, display_name, region, game:games(name,slug)')
          .or(`name.ilike.%${q}%,league_name.ilike.%${q}%,event_name.ilike.%${q}%`)
          .order('begin_at', { ascending: false, nullsFirst: false })
          .limit(4),
      ])
      setResults({
        teams:       takimlar,
        players:     playerRes.data || [],
        tournaments: tourRes.data   || [],
      })
    } catch (e) {
      console.error('NavSearch fetch:', e)
    } finally {
      setLoading(false)
    }
  }

  function handleChange(e) {
    const val = e.target.value
    setQ(val)
    clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => fetchQuickResults(val), 250)
  }

  useEffect(() => {
    return () => {
      clearTimeout(debounceRef.current)
    }
  }, [])

  function handleSubmit(e) {
    e.preventDefault()
    if (!q.trim()) return
    setFocused(false)
    navigate(`/search?q=${encodeURIComponent(q.trim())}`)
  }

  const hasResults = results.teams.length > 0 || results.players.length > 0 || results.tournaments.length > 0
  const showDrop   = focused && q.trim().length >= 2

  // ustuneBin (masaüstü satırı): yerleşimde hep 180 px; odakta 260'a sola doğru menünün
  // üstüne biner. Eskiden genişleyince menü satırını itiyor, ikonlar eziliyordu.
  return (
    <div style={ustuneBin
      ? { position: 'relative', flexShrink: 0, width: 180, height: 34 }
      : { position: 'relative', flexShrink: 0 }}>
      {/* Input */}
      <form onSubmit={handleSubmit} style={ustuneBin ? { position: 'absolute', right: 0, top: '50%', transform: 'translateY(-50%)', zIndex: 2 } : undefined}>
        <div style={{
          display: 'flex', alignItems: 'center', gap: 6,
          background: focused ? 'var(--surface-2)' : 'var(--surface)',
          border: `1.5px solid ${focused ? FEXT.accent : 'var(--line-2)'}`,
          borderRadius: 10, padding: '5px 10px',
          transition: 'all .2s',
          boxShadow: focused ? `0 0 0 3px ${FEXT.accentGlow}` : 'none',
          width: focused ? 'min(260px, 70vw)' : 180,
        }}>
          <span style={{ color: focused ? FEXT.accent : 'var(--text-4)',
            flexShrink: 0, transition: 'color .2s', display: 'inline-flex' }}><Search size={14} /></span>
          <input
            ref={inputRef}
            type="text"
            value={q}
            onChange={handleChange}
            onFocus={() => setFocused(true)}
            placeholder="Ara…"
            style={{
              flex: 1, background: 'none', border: 'none', outline: 'none',
              color: 'var(--text)', fontSize: 13, minWidth: 0,
            }}
          />
          {/* Kısayol rozeti — Mac'te ⌘K, diğerlerinde Ctrl K. Yalnız masaüstü satırında:
              hamburger menüsü dar pencerede (fareli cihazda da) telefon görünümüdür */}
          {!focused && KISAYOL_IPUCU && ustuneBin && (
            <span style={{
              fontSize: yazi(9), padding: '2px 5px', borderRadius: 4,
              background: 'var(--surface-2)', border: '1px solid var(--line)',
              color: 'var(--text-4)', flexShrink: 0, fontFamily: 'monospace', whiteSpace: 'nowrap',
            }}>{IS_MAC ? '⌘K' : 'Ctrl K'}</span>
          )}
          {/* Clear */}
          {focused && q && (
            <button
              type="button"
              onClick={() => { setQ(''); setResults({ teams: [], players: [], tournaments: [] }); inputRef.current?.focus() }}
              style={{ background: 'none', border: 'none', color: 'var(--text-4)',
                cursor: 'pointer', padding: 0, flexShrink: 0, display: 'inline-flex' }}
            ><XIcon size={14} /></button>
          )}
          {/* Loading dot */}
          {loading && (
            <div style={{
              width: 6, height: 6, borderRadius: '50%',
              background: FEXT.accent, flexShrink: 0,
              animation: 'pulse 1s infinite',
            }} />
          )}
        </div>
      </form>

      {/* Dropdown */}
      {showDrop && (
        <div
          ref={dropdownRef}
          style={{
            position: 'absolute', top: 'calc(100% + 8px)', right: 0,
            width: 320, background: 'var(--surface)',
            border: '1px solid var(--line)', borderRadius: 14,
            boxShadow: '0 12px 40px rgba(0,0,0,.55)',
            overflow: 'hidden', zIndex: 9999,
            animation: 'fadeUp .15s ease',
          }}
        >
          {!hasResults && !loading && (
            <div style={{ padding: '20px', textAlign: 'center',
              fontSize: 12, color: 'var(--text-4)' }}>
              "{q}" için sonuç yok
            </div>
          )}

          {/* Teams */}
          {results.teams.length > 0 && (
            <div>
              <div style={{ padding: '8px 14px 4px', fontSize: yazi(9), color: 'var(--text-5)',
                fontWeight: 700, letterSpacing: '1.5px', textTransform: 'uppercase', display: 'flex', alignItems: 'center', gap: 5 }}>
                <Shield size={11} /> Takımlar
              </div>
              {results.teams.map(t => (
                <div
                  key={t.id}
                  onMouseDown={() => { setFocused(false); navigate(`/team/${t.id}`) }}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 10,
                    padding: '8px 14px', cursor: 'pointer',
                    transition: 'background .12s',
                  }}
                  onMouseEnter={e => e.currentTarget.style.background = 'var(--surface-2)'}
                  onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
                >
                  {t.logo_url
                    ? <img src={t.logo_url} alt={t.name}
                        style={{ width: 26, height: 26, objectFit: 'contain', flexShrink: 0 }} />
                    : <div style={{ width: 26, height: 26, borderRadius: 6,
                        background: 'var(--surface-2)', flexShrink: 0,
                        display: 'flex', alignItems: 'center', justifyContent: 'center',
                        color: 'var(--text-5)' }}><Shield size={13} /></div>
                  }
                  <span style={{ fontSize: 13, color: 'var(--text-2)',
                    overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {t.name}
                  </span>
                  {t.acronym && t.acronym !== t.name && (
                    <span lang="en" style={{ fontSize: yazi(10), fontWeight: 700, color: 'var(--text-5)',
                      flexShrink: 0 }}>{t.acronym}</span>
                  )}
                  {/* Aynı adlı takımlar (Eternal Fire CS2 / VALORANT) oyunla ayrılır */}
                  <OyunRozeti oyun={t.game} style={{ marginLeft: 'auto' }} />
                </div>
              ))}
            </div>
          )}

          {/* Players */}
          {results.players.length > 0 && (
            <div style={{ borderTop: results.teams.length > 0 ? '1px solid var(--line)' : 'none' }}>
              <div style={{ padding: '8px 14px 4px', fontSize: yazi(9), color: 'var(--text-5)',
                fontWeight: 700, letterSpacing: '1.5px', textTransform: 'uppercase', display: 'flex', alignItems: 'center', gap: 5 }}>
                <User size={11} /> Oyuncular
              </div>
              {results.players.map(p => (
                <div
                  key={p.id}
                  onMouseDown={() => { setFocused(false); navigate(`/player/${p.id}`) }}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 10,
                    padding: '8px 14px', cursor: 'pointer',
                    transition: 'background .12s',
                  }}
                  onMouseEnter={e => e.currentTarget.style.background = 'var(--surface-2)'}
                  onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
                >
                  {p.image_url
                    ? <img src={p.image_url} alt={p.nickname}
                        style={{ width: 26, height: 26, objectFit: 'cover',
                          borderRadius: '50%', flexShrink: 0 }} />
                    : <div style={{ width: 26, height: 26, borderRadius: '50%',
                        background: 'var(--surface-2)', flexShrink: 0,
                        display: 'flex', alignItems: 'center', justifyContent: 'center',
                        color: 'var(--text-5)' }}><User size={13} /></div>
                  }
                  <span style={{ fontSize: 13, color: 'var(--text-2)',
                    overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {p.nickname}
                  </span>
                  {p.real_name && (
                    <span style={{ fontSize: yazi(11), color: 'var(--text-5)', flexShrink: 1,
                      overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {p.real_name}
                    </span>
                  )}
                  {p.role && (
                    <span style={{ marginLeft: 'auto', fontSize: yazi(9), padding: '2px 6px',
                      borderRadius: 4, background: 'var(--surface-2)', color: 'var(--text-4)',
                      flexShrink: 0 }}>{p.role}</span>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Tournaments */}
          {results.tournaments.length > 0 && (
            <div style={{ borderTop: (results.teams.length > 0 || results.players.length > 0) ? '1px solid var(--line)' : 'none' }}>
              <div style={{ padding: '8px 14px 4px', fontSize: yazi(9), color: 'var(--text-5)',
                fontWeight: 700, letterSpacing: '1.5px', textTransform: 'uppercase', display: 'flex', alignItems: 'center', gap: 5 }}>
                <Trophy size={11} /> Turnuvalar
              </div>
              {results.tournaments.map(t => (
                <div
                  key={t.id}
                  onMouseDown={() => { setFocused(false); navigate(`/tournament/${t.id}`) }}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 10,
                    padding: '8px 14px', cursor: 'pointer', transition: 'background .12s',
                  }}
                  onMouseEnter={e => e.currentTarget.style.background = 'var(--surface-2)'}
                  onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
                >
                  <div style={{ width: 26, height: 26, borderRadius: 6, background: 'var(--surface-2)', flexShrink: 0,
                    display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--text-3)' }}><Trophy size={13} /></div>
                  <span style={{ fontSize: 13, color: 'var(--text-2)', minWidth: 0,
                    overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {tournamentDisplayName(t, { game: normalizeGameId(t.game?.slug ?? t.game?.name) })}
                  </span>
                  <OyunRozeti oyun={t.game} style={{ marginLeft: 'auto' }} />
                  {t.tier && (
                    <span style={{ fontSize: yazi(9), padding: '2px 6px',
                      borderRadius: 4, background: 'var(--surface-2)', color: 'var(--text-4)', flexShrink: 0 }}>
                      {String(t.tier).toUpperCase()}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Footer: full search */}
          <div
            onMouseDown={handleSubmit}
            style={{
              padding: '10px 14px',
              borderTop: '1px solid var(--line)',
              display: 'flex', alignItems: 'center', gap: 8,
              cursor: 'pointer', transition: 'background .12s',
            }}
            onMouseEnter={e => e.currentTarget.style.background = 'var(--surface-2)'}
            onMouseLeave={e => e.currentTarget.style.background = 'transparent'}
          >
            <span style={{ color: FEXT.accentText, display: 'inline-flex' }}><Search size={13} /></span>
            <span style={{ fontSize: 12, color: 'var(--text-3)' }}>
              "<span style={{ color: FEXT.accentText, fontWeight: 700 }}>{q}</span>" için tüm sonuçları gör
            </span>
            {KISAYOL_IPUCU && <span style={{ marginLeft: 'auto', fontSize: yazi(10), color: 'var(--text-5)', display: 'inline-flex', alignItems: 'center', gap: 4 }}>Enter <CornerDownLeft size={11} /></span>}
          </div>
        </div>
      )}
    </div>
  )
}

/* ─── GameSelectorBar ───────────────────────────────────────────────────────── */
function GameSelectorBar() {
  const { activeGame, setActiveGame } = useGame()
  const location = useLocation()
  const rowRef = useRef(null)
  // Aktif sekmenin altındaki çizgi artık her butonun kendi border'ı değil;
  // tek bir şerit ölçülen konuma KAYIYOR. Filtre değişimi anlık sıçrama
  // yerine yönü olan bir harekete dönüşüyor.
  const [indicator, setIndicator] = useState({ left: 0, width: 0, color: 'transparent', ready: false })

  useEffect(() => {
    const measure = () => {
      const row = rowRef.current
      const el = row?.querySelector('[data-game-active="true"]')
      if (!row || !el) { setIndicator(prev => ({ ...prev, width: 0 })); return }
      setIndicator({
        left: el.offsetLeft,
        width: el.offsetWidth,
        color: el.dataset.gameColor || 'var(--accent-fg)',
        ready: true,
      })
    }
    // Yazı tipi geç yüklenirse genişlik kayar → bir frame sonra tekrar ölç.
    measure()
    const raf = window.requestAnimationFrame(measure)
    window.addEventListener('resize', measure)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', measure)
    }
  }, [activeGame, location.pathname])

  // Sadece belirli sayfalarda göster. /rankings ve /players yok: tek oyun
  // ister, kendi sekmesini tutar (useSayfaOyunu); ortak filtreyle çelişmesin.
  const showOn = ['/', '/matches', '/tournaments']
  if (!showOn.includes(location.pathname)) return null

  return (
    <div className="scroll-fade-x" style={{
      background: 'var(--bg)', borderBottom: '1px solid var(--line)',
      overflowX: 'auto', scrollbarWidth: 'none',
    }}>
      <div ref={rowRef} style={{
        position: 'relative',
        display: 'flex', gap: 4,
        maxWidth: 1440, margin: '0 auto', padding: '6px 16px',
      }}>
        <span
          aria-hidden="true"
          style={{
            position: 'absolute',
            bottom: 4,
            left: 0,
            height: 2,
            width: indicator.width,
            borderRadius: 2,
            background: indicator.color,
            transform: `translateX(${indicator.left}px)`,
            opacity: indicator.width ? 1 : 0,
            // İlk ölçümde kaymasın (soldan fırlamış gibi durur), sonra kaysın.
            transition: indicator.ready
              ? 'transform .32s cubic-bezier(.2,.8,.3,1), width .32s cubic-bezier(.2,.8,.3,1), background .25s, opacity .2s'
              : 'none',
            pointerEvents: 'none',
          }}
        />
        {GAMES.map(g => {
          const active = activeGame === g.id
          return (
            <button
              key={g.id}
              data-game-active={active ? 'true' : 'false'}
              data-game-color={g.color}
              onClick={() => setActiveGame(g.id)}
              disabled={g.soon}
              style={{
                display: 'flex', alignItems: 'center', gap: 7,
                padding: '8px 12px', border: 'none', background: 'transparent',
                color: active ? 'var(--text)' : g.soon ? 'var(--text-5)' : 'var(--text-3)',
                fontSize: yazi(11), fontWeight: active ? 800 : 600,
                letterSpacing: '.5px', textTransform: 'uppercase',
                cursor: g.soon ? 'default' : 'pointer',
                transition: 'color .2s, transform .2s cubic-bezier(.2,.8,.3,1)',
                whiteSpace: 'nowrap', flexShrink: 0,
              }}
              onMouseEnter={e => {
                if (g.soon) return
                if (!active) e.currentTarget.style.color = g.color
                e.currentTarget.style.transform = 'translateY(-1px)'
              }}
              onMouseLeave={e => {
                if (g.soon) return
                if (!active) e.currentTarget.style.color = 'var(--text-3)'
                e.currentTarget.style.transform = 'translateY(0)'
              }}
            >
              {/* Oyun marka logosu (yoksa "all" → brand-renkli nokta) */}
              {GAME_ICON_PATHS[g.id]
                ? <GameLogo game={g.id} size={15} color={g.soon ? 'var(--text-5)' : g.color} />
                : <span style={{ width: 7, height: 7, borderRadius: '50%', flexShrink: 0, background: g.soon ? 'var(--text-5)' : g.color }} />
              }
              <span lang={adDili(g.shortLabel ?? g.label)}>{g.shortLabel ?? g.label}</span>
              {g.soon && (
                <span style={{ fontSize: yazi(8), padding: '1px 4px', borderRadius: 4,
                  background: 'var(--surface-2)', color: 'var(--text-4)', letterSpacing: 0 }}>Yakında</span>
              )}
            </button>
          )
        })}
      </div>
    </div>
  )
}

/* ─── RouteTransition ───────────────────────────────────────────────────────
 * Sayfa geçiş animasyonu.
 *
 * NEDEN key={pathname} DEĞİL: rotalar lazy. Yeni rotanın chunk'ı henüz
 * inmemişse Suspense birincil ağacı display:none ile gizler; key'e bağlı CSS
 * animasyonu o sırada GİZLİYKEN oynayıp biter, içerik göründüğünde animasyon
 * çoktan tükenmiştir — ilk ziyarette hiç görünmez. Üstelik key değişimi tüm
 * rotayı remount ederdi (gereksiz veri çekimi).
 *
 * Bunun yerine efekt kullanıyoruz: React, askıya alınmış bir ağacın
 * efektlerini ağaç GERÇEKTEN gösterilene kadar çalıştırmaz. Sınıfı silip
 * reflow zorlayarak animasyonu tam o anda baştan başlatıyoruz; remount yok.
 */
function RouteTransition({ pathname, children }) {
  const ref = useRef(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.classList.remove('route-in')
    void el.offsetWidth        // reflow — animasyonun yeniden başlaması için şart
    el.classList.add('route-in')
  }, [pathname])

  return <div ref={ref} className="route-in">{children}</div>
}

function RealtimeToastBridge() {
  const { user, profile } = useAuth()
  const { followedTeamIds } = useUser()
  const shownRef = useRef(new Map())
  const followedRef = useRef([])
  const { pathname } = useLocation()
  const yolRef = useRef(pathname)
  useEffect(() => { yolRef.current = pathname }, [pathname])
  useEffect(() => { followedRef.current = (followedTeamIds || []).map(Number) }, [followedTeamIds])
  // Kanal yalnız takip edilen takım varken açık: bildirim yalnız onlar için.
  // Takipsiz ziyaretçi ana sayfa dışında hiç websocket açmaz (Realtime bağlantı kotası).
  const takipVar = (followedTeamIds || []).length > 0

  const canManualTest = !!(
    import.meta.env.DEV
    || String(profile?.username || '').toLowerCase() === 'admin'
    || String(user?.email || '').toLowerCase().includes('admin')
  )

  const handleManualNotificationTest = useCallback((kind = 'start') => {
    const notification = buildManualTestNotification(kind)
    if (!notification) return

    const text = `${notification.title} ${notification.message}`
    if (notification.variant === 'success') {
      toast.success(text, { duration: 3600 })
    } else if (notification.variant === 'live') {
      toast(text, { duration: 3000, icon: '⚡' })
    } else {
      toast(text, { duration: 3200, icon: '📡' })
    }
    triggerBrowserMatchNotification(notification)
  }, [])

  useEffect(() => {
    // Bildirim izni sayfa yükünde İSTENMEZ (Lighthouse best-practice + kötü UX).
    // İzin, kullanıcı bir takım takip edince istenir (UserContext.followTeam).
    // Burada yalnızca zaten verilmiş izni kontrol et, prompt açma.
    requestBrowserNotificationPermission({ allowPrompt: false })
    if (!takipVar) return undefined

    const unsubscribe = subscribeToMatchesUpdates(async payload => {
      if (payload?.eventType === 'RESYNC') return
      const row = payload?.new || {}
      const aId = Number(row.team_a_id), bId = Number(row.team_b_id)

      // SADECE FAVORİLER: maç, takip edilen bir takımı içermiyorsa bildirme.
      const followed = followedRef.current
      if (!followed.length) return
      if (!followed.includes(aId) && !followed.includes(bId)) return

      // Bu güncelleme aslında bir bildirim üretiyor mu? (isim çekmeden önce ucuz kontrol)
      if (!buildMatchRealtimeNotification(payload)) return

      // Realtime payload isim taşımaz → iki takımın adını çek (okunur metin için).
      let teamNames = new Map()
      let takimlar = new Map()
      try {
        const ids = [aId, bId].filter(Number.isFinite)
        const { data } = await supabase.from('teams').select('id,name,acronym,logo_url').in('id', ids)
        takimlar = new Map((data || []).map(t => [t.id, t]))
        teamNames = new Map((data || []).map(t => [t.id, t.name]))
      } catch { /* isim gelmezse "Takım A/B" fallback */ }

      const notification = buildMatchRealtimeNotification(payload, { teamNames })
      if (!notification) return

      const now = Date.now()
      const previousAt = shownRef.current.get(notification.dedupeKey) || 0
      if ((now - previousAt) < 9000) return

      shownRef.current.set(notification.dedupeKey, now)
      if (shownRef.current.size > 120) {
        const expiry = now - (60 * 1000)
        for (const [key, ts] of shownRef.current.entries()) {
          if (ts < expiry) shownRef.current.delete(key)
        }
      }

      // Maç başladı: logolu kart, köşeden kayar, "İzle" maç sayfasını açar. O maçın sayfasındaysa gösterme.
      if (notification.title === 'Maç başladı') {
        if (yolRef.current !== `/match/${row.id}`) {
          const mac = { id: row.id, team_a: takimlar.get(aId) || { id: aId, name: teamNames.get(aId) }, team_b: takimlar.get(bId) || { id: bId, name: teamNames.get(bId) } }
          const takipId = followed.includes(aId) ? aId : bId
          toast.custom(t => <MacBasladiKarti t={t} mac={mac} takipId={takipId} />, { id: `mac-basladi-${row.id}`, duration: 6000 })
        }
        triggerBrowserMatchNotification(notification)
        return
      }

      const text = `${notification.title} · ${notification.message}`
      const options = {
        duration: notification.variant === 'live' ? 2800 : 3600,
      }

      if (notification.variant === 'success') {
        toast.success(text, options)
      } else if (notification.variant === 'live') {
        toast(text, { ...options, icon: '⚡' })
      } else {
        toast(text, { ...options, icon: '📡' })
      }

      triggerBrowserMatchNotification(notification)
    })

    return () => {
      unsubscribe?.()
    }
  }, [takipVar])

  return (
    <>
      {canManualTest && (
        <div style={{
          position: 'fixed',
          right: 16,
          bottom: 84, // telefonda alt gezinme çubuğunun üstünde kalsın
          zIndex: 10001,
          display: 'flex',
          gap: 8,
        }}>
          <button
            type='button'
            onClick={() => handleManualNotificationTest('start')}
            style={{
              background: 'rgba(22,22,22,.95)',
              color: '#ffd66f',
              border: '1px solid rgba(255,214,111,.35)',
              borderRadius: 999,
              padding: '7px 12px',
              fontSize: yazi(11),
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            Test Notification
          </button>
          <button
            type='button'
            onClick={() => handleManualNotificationTest('finish')}
            style={{
              background: 'rgba(22,22,22,.95)',
              color: '#8ff3b4',
              border: '1px solid rgba(143,243,180,.35)',
              borderRadius: 999,
              padding: '7px 10px',
              fontSize: yazi(11),
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            Test Finish
          </button>
        </div>
      )}

      <Toaster
        position='top-right'
        gutter={10}
        toastOptions={{
          style: {
            background: 'var(--surface-2)',
            color: 'var(--text-1)',
            border: '1px solid var(--line-2)',
            boxShadow: '0 10px 26px var(--shadow)',
            fontSize: 12,
          },
        }}
      />
    </>
  )
}

/* ─── RecoveryGate ──────────────────────────────────────────────────────────────
   Şifre-kurtarma linkinden gelen kullanıcı, YENİ ŞİFRE belirlemeden hiçbir sayfaya
   gidemesin — aksi halde link'le girip şifre koymadan çıkınca eski (bilinmeyen)
   şifreye kilitleniyordu. Yeni şifre kaydedilince (veya çıkış) recoveryMode temizlenir. */
function RecoveryGate() {
  const { recoveryMode } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  useEffect(() => {
    if (recoveryMode && location.pathname !== '/reset-password') {
      navigate('/reset-password', { replace: true })
    }
  }, [recoveryMode, location.pathname, navigate])
  return null
}

/* Sayfa (pathname) değişince pencereyi başa sar — SPA'da yeni sayfaya gidince
   eski scroll konumu kalıyordu. Yalnız pathname'e bağlı → filtre/sekme sorgu
   parametresi değişimi scroll'u sıfırlamaz. */
function ScrollToTop() {
  const { pathname } = useLocation()
  useEffect(() => {
    window.scrollTo({ top: 0, left: 0, behavior: 'auto' })
  }, [pathname])
  return null
}

/* ─── AppShell ──────────────────────────────────────────────────────────────── */
// Yalnız uygulamada yüklenir (push); web paketine girmez.
const UygulamaKopru = UYGULAMA ? lazy(() => import('./components/UygulamaKopru')) : null

function AppShell() {
  const { pathname } = useLocation()
  const altGezinme = useAltGezinme()
  return (
    <div style={{ minHeight: '100vh', background: 'var(--bg)', color: 'var(--text)' }}>
      <a href="#main-content" className="skip-link">İçeriğe geç</a>
      <ScrollToTop />
      <RecoveryGate />
      <RealtimeToastBridge />
      {UygulamaKopru && <Suspense fallback={null}><UygulamaKopru /></Suspense>}
      <NavbarComponent navLinks={NAV_LINKS} SearchComponent={NavSearch} />
      <GameSelectorBar />
      {/* minHeight <main>'de: yalnız Suspense yedeğinde olunca rota chunk'ı inip sayfa
          kendi kısa "yükleniyor" hâlini çizdiğinde footer ekranın üstüne çıkıyor, veri
          gelince aşağı itiliyordu (PSI'de 4 sayfada CLS'nin çoğu, LCP öğesi footer). */}
      <main id="main-content" style={{ minHeight: 'calc(100vh - 58px)' }}>
      <ErrorBoundary resetKey={pathname}>
      <Suspense fallback={(
        <div style={{ maxWidth: 1440, margin: '0 auto', padding: '18px 16px 26px' }}>
          <div style={{ height: 12, width: 190, borderRadius: 999, background: 'var(--surface-2)', marginBottom: 14 }} />
          <div style={{ position: 'relative' }}>
            <div style={{ height: 170, borderRadius: 14, background: 'linear-gradient(90deg,var(--surface) 20%,var(--surface-2) 50%,var(--surface) 80%)', backgroundSize: '200% 100%', animation: 'appRouteLoad 1.3s ease-in-out infinite' }} />
            <YukleniyorFextopus />
          </div>
          <style>{`@keyframes appRouteLoad { 0%{background-position:200% 0} 100%{background-position:-200% 0} }`}</style>
        </div>
      )}>
        <RouteTransition pathname={pathname}>
        <Routes>
          <Route path="/"                         element={<Dashboard />}      />
          <Route path="/matches"                  element={<Matches />}        />
          <Route path="/tournaments"              element={<TournamentsListPage />} />
          <Route path="/match/:id"                element={<MatchDetailPage />} />
          <Route path="/rankings"                 element={<RankingsPage />}   />
          <Route path="/stats"                    element={<StatsPage />}      />
          <Route path="/team/:teamId"             element={<TeamPage />}       />
          <Route path="/tournament/:tournamentId" element={<TournamentPage />} />
          <Route path="/lig/:slug"                element={<LigPage />}        />
          <Route path="/players"                  element={<PlayersPage />}    />
          <Route path="/player/:id"               element={<PlayerPage />}     />
          <Route path="/search"                   element={<SearchPage />}     />
          <Route path="/news"                     element={<NewsPage />}       />
          <Route path="/news/archive"             element={<NewsArchivePage />} />
          <Route path="/news/:newsId"             element={<NewsDetailPage />} />
          <Route path="/scout"                    element={<ScoutEnginePage />} />
          <Route path="/turk-takimlari"           element={<TurkTakimlariPage />} />
          <Route path="/login"                    element={<LoginPage />}      />
          <Route path="/register"                 element={<RegisterPage />}   />
          <Route path="/forgot-password"          element={<ForgotPasswordPage />} />
          <Route path="/reset-password"           element={<ResetPasswordPage />} />
          <Route path="/settings"                 element={<ProtectedRoute><ProfileSettings /></ProtectedRoute>} />

          {/* Yasal belgeler — KVKK/gizlilik zorunlulukları ve mağaza/reklam ön koşulu */}
          <Route path="/gizlilik"                 element={<LegalPage doc="privacy" />} />
          <Route path="/kullanim-kosullari"       element={<LegalPage doc="terms" />} />
          <Route path="/kvkk"                     element={<LegalPage doc="kvkk" />} />
          <Route path="*"                         element={<NotFoundPage />} />
        </Routes>
        </RouteTransition>
      </Suspense>
      </ErrorBoundary>
      </main>
      <Footer />
      {/* Telefonda alt gezinme; footer'ın sonu çubuğun altında kalmasın diye boşluk */}
      {altGezinme && (
        <>
          <div aria-hidden="true" style={{ height: `calc(${ALT_GEZINME_YUKSEKLIK}px + env(safe-area-inset-bottom))` }} />
          <AltGezinme />
        </>
      )}
    </div>
  )
}

/* ─── App root ──────────────────────────────────────────────────────────────── */
export default function App() {
  return (
    <Router>
      <AuthProvider>
        <UserProvider>
          <GameProvider>
            <AppShell />
            {!UYGULAMA && <Analytics />}
          </GameProvider>
        </UserProvider>
      </AuthProvider>
    </Router>
  )
}