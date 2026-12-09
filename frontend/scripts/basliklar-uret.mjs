// Güvenlik başlıklarını Functions yanıtlarına da taşır (10 Ara 2026).
//
// Cloudflare Pages `_headers` dosyasını YALNIZ statik yanıtlara uygular. `_routes.json`
// yollarında (/, /matches, /news/*, /match/* …) yanıtı middleware döndürdüğü için —
// insana giden SPA kabuğu dahil — CSP ve diğer başlıklar hiç gitmiyordu.
//
// Tek kaynak yine `public/_headers`: bu betik oradaki `/*` bloğunu ve tam yol bloklarını
// (`/scout` gibi) okuyup `lib/guvenlikBasliklari.js`'i yazar; middleware onu basar.
// Ayrıca CSP'deki sha256'ların `dist/index.html`'deki satır içi betiklerle tuttuğunu
// denetler; tutmazsa derleme durur (CSP zorunlu → betik çalışmaz, site açılmaz).
//
// `npm run build`'de `vite build`'den sonra koşar (dist/index.html gerekli).
import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const kok = join(dirname(fileURLToPath(import.meta.url)), '..')
const kaynak = readFileSync(join(kok, 'public/_headers'), 'utf8')

// _headers ayrıştır: girintisiz satır = yol, girintili "Ad: değer" = başlık.
const bloklar = []
for (const satir of kaynak.split(/\r?\n/)) {
  if (!satir.trim() || satir.trim().startsWith('#')) continue
  if (!/^\s/.test(satir)) { bloklar.push({ yol: satir.trim(), basliklar: {} }); continue }
  const m = satir.trim().match(/^([A-Za-z0-9-]+):\s*(.+)$/)
  if (!m || !bloklar.length) throw new Error(`_headers okunamadı: "${satir.trim()}"`)
  bloklar.at(-1).basliklar[m[1]] = m[2]
}

const genel = bloklar.find(b => b.yol === '/*')?.basliklar
if (!genel || !genel['Content-Security-Policy']) throw new Error('_headers: /* bloğunda CSP yok')
// Tam yol blokları (yıldızsız, alan adsız); /assets/* gibi kalıplar Functions'ta koşmaz.
const yollar = Object.fromEntries(bloklar.filter(b => b.yol.startsWith('/') && !b.yol.includes('*')).map(b => [b.yol, b.basliklar]))

// CSP hash denetimi: dist/index.html'deki src'siz, çalıştırılabilir satır içi betikler.
const dist = join(kok, 'dist/index.html')
if (existsSync(dist)) {
  const html = readFileSync(dist, 'utf8')
  const csp = genel['Content-Security-Policy']
  const betikler = [...html.matchAll(/<script(\s[^>]*)?>([\s\S]*?)<\/script>/g)]
    .filter(([, attr = '']) => !/\ssrc=/.test(attr) && !/type="application\/(ld\+)?json"/.test(attr))
  for (const [, , govde] of betikler) {
    const hash = `'sha256-${createHash('sha256').update(govde, 'utf8').digest('base64')}'`
    if (!csp.includes(hash)) {
      console.error(`basliklar-uret: dist/index.html satır içi betiğinin hash'i CSP'de yok: ${hash}\n` +
        '→ public/_headers script-src\'teki eski hash\'i bununla değiştir.')
      process.exit(1)
    }
  }
  console.log(`basliklar-uret: CSP hash'leri tutuyor (${betikler.length} satır içi betik)`)
}

const cikti = `// OTOMATİK ÜRETİLİR (scripts/basliklar-uret.mjs) — elle düzenleme; kaynak public/_headers.
// Cloudflare _headers'ı Functions yanıtlarına uygulamaz; functions/_middleware.js bunları basar.
export const GENEL_BASLIKLAR = ${JSON.stringify(genel, null, 2)}

export const YOL_BASLIKLARI = ${JSON.stringify(yollar, null, 2)}
`
const hedef = join(kok, 'lib/guvenlikBasliklari.js')
if (!existsSync(hedef) || readFileSync(hedef, 'utf8') !== cikti) {
  writeFileSync(hedef, cikti)
  console.log('basliklar-uret: lib/guvenlikBasliklari.js güncellendi')
} else {
  console.log('basliklar-uret: lib/guvenlikBasliklari.js güncel')
}
