/**
 * SEO sitemap üreticisi — Gemini #15. 9 Ara 2026'dan beri DERLEMEDE statik dosyaya yazılır
 * (`scripts/sitemap-uret.mjs`, ücretsiz Functions'ın 10 ms CPU sınırına sığmıyor); öncesinde
 * Vercel Edge'de istek anında üretiliyordu. Aşağıdaki ilk paragraf o döneme ait.
 *
 * Statik dosya üretip commit'lemek + .gitignore ile boğuşmak yerine: istek anında
 * Supabase'den güncel slug'ları çekip doğru domainle XML basar. Agresif edge cache
 * (s-maxage=1 gün) → ağır üretim günde ~1 kez çalışır.
 *
 * Dosyalar (tür = `sitemap()`'in 3. argümanı):
 *   /sitemap.xml           → index (alt-sitemap'leri listeler)
 *   /sitemap-static.xml    → ?type=static
 *   /sitemap-news.xml      → ?type=news
 *   /sitemap-matches.xml   → ?type=matches   (sadece finished)
 *   /sitemap-tournaments.xml, /sitemap-teams.xml, /sitemap-players.xml
 *   /sitemap-ligler.xml    → ?type=ligler   (kalıcı /lig/<slug> sayfaları)
 *
 * Domain: SITE_URL env (kanonik) → yoksa request origin (pages.dev'de test için).
 */
// İstek başına handler'dan gelir (Cloudflare'de process.env yok).
let SB = ''
let KEY = ''
let SITE = ''

const CHILDREN = ['static', 'ligler', 'news', 'matches', 'tournaments', 'teams', 'players']
// 'players' 2026-08-25'te ÇIKARILMIŞTI (5.882 ince sayfa crawl bütçesini yiyordu),
// 2026-09-12'de KALİTE FİLTRESİYLE geri eklendi. O günkü karar doğruydu: sayfalarda
// hiç veri yoktu. Koşul değişti — player_match_stats artık 6.330 satır / 340 oyuncu
// taşıyor ve sayfa gerçek sayı (maç, K/D, kazanma oranı, kafa vuruşu) basıyor.
// Filtre aşağıda: yalnız PLAYER_MIN_MATCHES ve üzeri maçı olanlar (~233 sayfa,
// 6.509 değil). Hepsini değil, hak edeni taratıyoruz.

const TR = { ç: 'c', ğ: 'g', ı: 'i', İ: 'i', ö: 'o', ş: 's', ü: 'u' }
function slugify(t) {
  return String(t || '')
    .replace(/[çğıİöşüÇĞÖŞÜ]/g, c => TR[c] ?? TR[c.toLowerCase()] ?? c)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 70)
}
function newsSlug(row) {
  if (row.content_type === 'transfer') {
    const id = `transfer_${row.id}`
    const s = slugify(row.title)
    return s ? `${s}-${id}` : id
  }
  if (row.content_type === 'haftalik') {
    const id = `haftalik_${row.id}`
    const s = slugify(row.title)
    return s ? `${s}-${id}` : id
  }
  if (row.content_type === 'tournament') {
    const id = `tournament_${row.tournament_id}`
    const s = slugify(row.title)
    return s ? `${s}-${id}` : id
  }
  const mid = row.match_id
  if (!mid) return `match_${row.id}`
  const s = slugify(row.title)
  return s ? `${s}-${mid}` : String(mid)
}

function xmlEsc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function baseUrl(req) {
  return (SITE || new URL(req.url).origin).replace(/\/+$/, '')
}

// Sitemap kapsamı — GSC teşhisi (2026-08-25): 27.960 URL'in %91'i "keşfedildi ama
// dizine eklenmedi". Google yeni bir alan adına bu ölçekte tarama bütçesi ayırmıyor;
// ince sayfalar site geneli kalite puanını da düşürüyor. Kapsam daraltıldı.
const SITEMAP_MATCH_DAYS = 365   // maç + turnuva penceresi
const TOP_TIERS = ['S', 'A']     // yalnız üst-tier (tier değerleri büyük harf)
const SITEMAP_YAKIN_GUN = 14      // yaklaşan maç penceresi (bot HTML'in kart penceresiyle aynı: +14 gün)
const TEAM_MIN_MATCHES = 10      // takım sayfası için son 1 yıldaki asgari maç sayısı
const PLAYER_MIN_MATCHES = 3     // oyuncu sayfası için asgari istatistikli maç (scout eşiğiyle aynı)

// Hata sessizce yutulmaz: eskiden `!res.ok`'ta döngü kırılıp boş ya da yarım urlset
// 200 ile dönüyor ve bir gün önbellekte kalıyordu (maç sitemap'i Google'a 0 URL gitti).
// Şimdi fırlatır → handler 503 + no-store döner, önbellek ve Google eski iyi kopyayı tutar.
async function fetchAll(table, select, filter, sira = 'id') {
  if (!SB || !KEY) throw new Error('Supabase ortam değişkenleri yok')
  const rows = []
  const size = 1000
  for (let i = 0; i < 40; i++) {
    const url = `${SB}/rest/v1/${table}?select=${encodeURIComponent(select)}` +
      (filter ? `&${filter}` : '') +
      `&order=${sira}.asc&limit=${size}&offset=${i * size}`
    const istek = () => fetch(url, { headers: { apikey: KEY, Authorization: `Bearer ${KEY}` } })
    let res = await istek().catch(() => null)
    if (!res?.ok) res = await istek()   // geçici hataya bir şans daha
    if (!res.ok) throw new Error(`${table} ${res.status}`)
    const batch = await res.json()
    if (!Array.isArray(batch) || batch.length === 0) break
    rows.push(...batch)
    if (batch.length < size) break
  }
  return rows
}

// Dizin dışı haberler (6 Kas, kurucu kararı): Türk takımı olmayan C/D/bilinmeyen seviye
// maç haberi. Bota noindex döner (middleware.js `haberDizinDisi`, aynı kural); haritaya girmez.
async function haberDizinDisiIdleri(rows) {
  const dusuk = rows.filter(r => r.content_type === 'match' && r.match_id != null
    && !['S', 'A', 'B'].includes(String(r.tier || '').trim().toUpperCase().charAt(0)))
  if (!dusuk.length) return new Set()
  const turk = new Set((await fetchAll('turk_takimlar', 'team_id', '', 'team_id')).map(t => t.team_id))
  const ids = [...new Set(dusuk.map(r => r.match_id))]
  const turkMac = new Set()
  for (let i = 0; i < ids.length; i += 150) {
    const maclar = await fetchAll('matches', 'id,team_a_id,team_b_id', `id=in.(${ids.slice(i, i + 150).join(',')})`)
    for (const m of maclar) if (turk.has(m.team_a_id) || turk.has(m.team_b_id)) turkMac.add(m.id)
  }
  return new Set(dusuk.filter(r => !turkMac.has(r.match_id)).map(r => r.id))
}

function urlset(urls) {
  const body = urls
    .map(u => {
      const parts = [`<loc>${xmlEsc(u.loc)}</loc>`]
      if (u.lastmod) parts.push(`<lastmod>${u.lastmod}</lastmod>`)
      if (u.changefreq) parts.push(`<changefreq>${u.changefreq}</changefreq>`)
      if (u.priority) parts.push(`<priority>${u.priority}</priority>`)
      return `  <url>${parts.join('')}</url>`
    })
    .join('\n')
  return `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${body}\n</urlset>\n`
}

function lastmod(row) {
  const d = row.updated_at || row.created_at
  if (!d) return null
  try { return new Date(d).toISOString().slice(0, 10) } catch { return null }
}

async function buildChild(type, base) {
  if (type === 'static') {
    const today = new Date().toISOString().slice(0, 10)
    const pages = [
      ['/', 'daily', '1.0'], ['/matches', 'daily', '0.9'], ['/news', 'daily', '0.9'],
      ['/news/archive', 'daily', '0.8'], ['/tournaments', 'daily', '0.8'],
      ['/rankings', 'weekly', '0.8'],
      // Oyuncu listesi: bot HTML'i istatistikli oyunculara link verir (oyuncu haritasıyla eş)
      ['/players', 'weekly', '0.6'],
      // Türk takımları merkez sayfası (Faz 3): her Türk maçı/haberiyle değişir
      ['/turk-takimlari', 'daily', '0.9'],
      // /stats — Fextopus isabet matrisi. Sitemap'te eksikti (sayfa 5 Eyl'de
      // eklendi); şeffaf sayı içerdiği için arama değeri yüksek.
      ['/stats', 'weekly', '0.7'],
      // Yasal belgeler — düşük öncelik ama indekslenebilir olmalı (AdSense ve
      // uygulama mağazaları erişilebilir bir gizlilik politikası URL'i ister).
      ['/gizlilik', 'yearly', '0.3'], ['/kullanim-kosullari', 'yearly', '0.3'],
      ['/kvkk', 'yearly', '0.3'],
    ]
    // Yasal sayfalar (yearly) her gün değişmiyor: her derlemede "bugün" yazmak lastmod'u
    // güvenilmez kılar, Google da tüm haritanın lastmod'unu yok saymaya başlar → onlarda yok.
    return urlset(pages.map(([p, cf, pr]) => ({ loc: base + p, lastmod: cf === 'yearly' ? null : today, changefreq: cf, priority: pr })))
  }
  if (type === 'ligler') {
    // Kalıcı lig sayfaları (backend/sql/ligler.sql). Ayrı alt sitemap: lig RPC'si
    // arızalanırsa statik sitemap etkilenmesin. Sürüyor/yaklaşıyorsa lastmod bugün,
    // bitmişse etkinliğin bitiş günü (sayfa o günden beri değişmiyor).
    if (!SB || !KEY) throw new Error('Supabase ortam değişkenleri yok')
    const istek = () => fetch(`${SB}/rest/v1/rpc/lig_listesi`, { headers: { apikey: KEY, Authorization: `Bearer ${KEY}` } })
    let res = await istek().catch(() => null)
    if (!res?.ok) res = await istek()
    if (!res.ok) throw new Error(`lig_listesi ${res.status}`)
    const ligler = await res.json()
    const today = new Date().toISOString().slice(0, 10)
    return urlset((Array.isArray(ligler) ? ligler : []).map(l => {
      const bitis = l.bitis ? new Date(l.bitis) : null
      const bitti = bitis && !Number.isNaN(bitis.getTime()) && bitis.getTime() < Date.now()
      return { loc: `${base}/lig/${l.slug}`, lastmod: bitti ? bitis.toISOString().slice(0, 10) : today, changefreq: 'daily', priority: '0.9' }
    }))
  }
  if (type === 'news') {
    const tum = await fetchAll('news_articles', 'id,match_id,tournament_id,title,content_type,created_at,tier')
    const disarida = await haberDizinDisiIdleri(tum)
    const rows = tum.filter(r => !disarida.has(r.id))
    return urlset(rows.map(r => ({ loc: `${base}/news/${newsSlug(r)}`, lastmod: lastmod(r), changefreq: 'weekly', priority: '0.8' })))
  }
  if (type === 'matches') {
    // SON 1 YIL + yalnız TIER S/A. GSC (2026-08-25): 27.960 URL'in 25.700'ü
    // "keşfedildi ama dizine eklenmedi" — Google tarama bütçesini alt-tier ve eski
    // maç sayfalarına harcamak istemiyor. Kapsamı daraltmak, bütçeyi indekslenmeye
    // değer sayfalara yoğunlaştırır. Sayfalar erişilebilir kalır (noindex DEĞİL),
    // sadece Google'a "önce şunları tara" diyoruz.
    const cutoff = new Date(Date.now() - SITEMAP_MATCH_DAYS * 86400000).toISOString()
    const rows = await fetchAll(
      'matches',
      'id,updated_at,tournament:tournaments!inner(tier)',
      `status=eq.finished&scheduled_at=gte.${encodeURIComponent(cutoff)}&tournament.tier=in.(${TOP_TIERS.join(',')})`
    )
    // + Türk takımının oynadığı C/D/seviyesiz maçlar (9 Ara 2026, kurucu kararı; B bilerek
    // dışarıda). Bot HTML'i bunları zaten dizinde tutuyor ama harita listelemiyordu.
    // Kural botHtml.js `macDizinDisi` ile AYNI olmalı (yoksa "haritada ama noindex"): orada
    // Türk takımı = teams.country_code 'TR' (turk_takimlar değil; elle istisna 2 takım farklı).
    const trTakim = (await fetchAll('teams', 'id', 'country_code=eq.TR')).map(t => t.id)
    const turkMaclari = trTakim.length
      ? (await fetchAll(
          'matches',
          'id,updated_at,tournament:tournaments(tier)',
          `status=eq.finished&scheduled_at=gte.${encodeURIComponent(cutoff)}` +
          `&or=(team_a_id.in.(${trTakim.join(',')}),team_b_id.in.(${trTakim.join(',')}))`,
        )).filter(r => !['S', 'A', 'B'].includes(String(r.tournament?.tier || '').trim().toUpperCase().charAt(0)))
      : []
    // + YAKLAŞAN maçlar (önümüzdeki SITEMAP_YAKIN_GUN gün; S/A + Türk takımlı). "X vs Y ne zaman"
    // araması maçtan ÖNCE yapılır; harita yalnız bitenleri listelediği için Google yaklaşan
    // sayfayı ancak iç linkten buluyordu. Bot HTML'i bu sayfaları zaten dizinde tutuyor
    // (`macDizinDisi`: iptal değil + S/A/B ya da Türk) → "haritada ama noindex" çıkmaz.
    // Harita her gece 04:00 TSİ yeniden derlendiği için pencere günlük kayar.
    const simdi = new Date().toISOString()
    const ufuk = new Date(Date.now() + SITEMAP_YAKIN_GUN * 86400000).toISOString()
    const yakinFiltre = `status=eq.not_started&scheduled_at=gte.${encodeURIComponent(simdi)}` +
      `&scheduled_at=lte.${encodeURIComponent(ufuk)}`
    const yaklasan = await fetchAll(
      'matches',
      'id,updated_at,tournament:tournaments!inner(tier)',
      `${yakinFiltre}&tournament.tier=in.(${TOP_TIERS.join(',')})`
    )
    const turkYaklasan = trTakim.length
      ? (await fetchAll(
          'matches',
          'id,updated_at,tournament:tournaments(tier)',
          `${yakinFiltre}&or=(team_a_id.in.(${trTakim.join(',')}),team_b_id.in.(${trTakim.join(',')}))`,
        )).filter(r => !['S', 'A', 'B'].includes(String(r.tournament?.tier || '').trim().toUpperCase().charAt(0)))
      : []
    const bitenler = [...rows, ...turkMaclari].map(r => ({ loc: `${base}/match/${r.id}`, lastmod: lastmod(r), changefreq: 'monthly', priority: '0.6' }))
    // Yaklaşan maç sayfası sık değişir (saat, kadro, Fextopus tahmini) → daily + biraz daha yüksek öncelik
    const yakinlar = [...yaklasan, ...turkYaklasan].map(r => ({ loc: `${base}/match/${r.id}`, lastmod: lastmod(r), changefreq: 'daily', priority: '0.7' }))
    const goruldu = new Set()
    return urlset([...yakinlar, ...bitenler].filter(u => !goruldu.has(u.loc) && goruldu.add(u.loc)))
  }
  if (type === 'tournaments') {
    // Yalnız S/A tier ve son 1 yıl — alt-tier turnuva sayfaları fikstür/sonuç
    // bakımından ince kalıyor ve Google zaten indekslemiyor. İSTİSNA Türk ligleri
    // (`turk_ligi`, ligler.sql: TCL, VCL Türkiye, TESFED): çoğu B/C ama sitenin Türkçe
    // ayrıştığı yer; /tournaments bot HTML'i de onları S/A ile birlikte listeliyor.
    const cutoff = new Date(Date.now() - SITEMAP_MATCH_DAYS * 86400000).toISOString()
    const rows = await fetchAll(
      'tournaments', 'id,updated_at',
      `or=(tier.in.(${TOP_TIERS.join(',')}),turk_ligi.is.true)&begin_at=gte.${encodeURIComponent(cutoff)}`
    )
    return urlset(rows.map(r => ({ loc: `${base}/tournament/${r.id}`, lastmod: lastmod(r), changefreq: 'weekly', priority: '0.6' })))
  }
  if (type === 'teams') {
    // Takım sayfaları GSC'de EN ÇOK gösterim alan sayfalarımız → agresif kesmiyoruz.
    // Ama 2.790 takımın çoğu bir-iki maçlık hayalet kadro. Ölçüt: son 1 yılda en az
    // TEAM_MIN_MATCHES maçı olmak = gösterilecek gerçek bir geçmişi var demek.
    // (Tier filtresi kullanılmadı: Türk takımlarının çoğu B-tier'da oynuyor ve
    // Türkiye pazarı bizim ana hedefimiz.)
    const cutoff = new Date(Date.now() - SITEMAP_MATCH_DAYS * 86400000).toISOString()
    const played = await fetchAll('matches', 'team_a_id,team_b_id',
      `scheduled_at=gte.${encodeURIComponent(cutoff)}`)
    const counts = new Map()
    for (const m of played) {
      for (const id of [m.team_a_id, m.team_b_id]) {
        if (id != null) counts.set(id, (counts.get(id) || 0) + 1)
      }
    }
    const keep = new Set([...counts.entries()].filter(([, n]) => n >= TEAM_MIN_MATCHES).map(([id]) => id))
    const rows = (await fetchAll('teams', 'id,updated_at')).filter(r => keep.has(r.id))
    return urlset(rows.map(r => ({ loc: `${base}/team/${r.id}`, lastmod: lastmod(r), changefreq: 'weekly', priority: '0.6' })))
  }
  if (type === 'players') {
    // 2026-08-25'te boş döndürülüyordu: 5.882 oyuncu sayfasının neredeyse hiçbirinde
    // veri yoktu ve ince içerik site geneli kalite puanını düşürüyordu. O kararın
    // dayanağı artık geçerli değil — ama dayanağı geçersiz kılan şey "hepsini geri
    // ekleyelim" demek değil: yalnız ÖLÇÜLEBİLİR geçmişi olan oyuncular giriyor.
    // PLAYER_MIN_MATCHES = 3 → ~233 sayfa (6.509 değil). Her biri maç sayısı, K/D,
    // kazanma oranı ve kafa vuruşu oranı taşıyor (bkz. middleware buildForPlayer).
    const sat = await fetchAll('player_match_stats', 'player_id,match_id')
    const macSayisi = new Map()
    for (const r of sat) {
      if (r.player_id == null || r.match_id == null) continue
      let set = macSayisi.get(r.player_id)
      if (!set) { set = new Set(); macSayisi.set(r.player_id, set) }
      set.add(r.match_id)
    }
    const kalanlar = new Set(
      [...macSayisi.entries()].filter(([, m]) => m.size >= PLAYER_MIN_MATCHES).map(([id]) => id),
    )
    if (!kalanlar.size) return urlset([])
    const rows = (await fetchAll('players', 'id,created_at')).filter(r => kalanlar.has(r.id))
    return urlset(rows.map(r => ({
      loc: `${base}/player/${r.id}`, lastmod: lastmod(r), changefreq: 'weekly', priority: '0.6',
    })))
  }
  return null
}

function buildIndex(base) {
  const now = new Date().toISOString().slice(0, 10)
  const entries = CHILDREN
    .map(t => `  <sitemap><loc>${xmlEsc(`${base}/sitemap-${t}.xml`)}</loc><lastmod>${now}</lastmod></sitemap>`)
    .join('\n')
  return `<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${entries}\n</sitemapindex>\n`
}

// type: null = index, yoksa CHILDREN'dan biri ('/sitemap-news.xml' → 'news').
export default async function sitemap(req, env, type) {
  SB = env?.VITE_SUPABASE_URL || ''
  KEY = env?.VITE_SUPABASE_ANON_KEY || ''
  SITE = env?.SITE_URL || ''
  const base = baseUrl(req)

  let xml
  if (!type) {
    xml = buildIndex(base)
  } else if (CHILDREN.includes(type)) {
    try {
      xml = await buildChild(type, base)
      // Bu türler hiçbir zaman gerçekten boş olmaz; boşsa sorgu bozulmuştur
      if (type !== 'static' && !xml.includes('<loc>')) throw new Error(`${type} boş`)
    } catch (e) {
      console.error('sitemap', type, e?.message)
      return new Response('Sitemap geçici olarak üretilemedi', {
        status: 503,
        headers: { 'cache-control': 'no-store', 'retry-after': '600' },
      })
    }
  }

  if (!xml) return new Response('Not found', { status: 404 })

  return new Response(xml, {
    headers: {
      'content-type': 'application/xml; charset=utf-8',
      'cache-control': 'public, s-maxage=86400, stale-while-revalidate=604800',
    },
  })
}
