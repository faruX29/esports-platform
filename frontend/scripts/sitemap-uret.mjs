// Site haritalarını derleme sonunda dist/'e statik XML olarak yazar (`npm run build`).
//
// Neden statik (9 Ara 2026): Cloudflare Pages Functions ücretsiz planda istek başına
// 10 ms CPU veriyor; haber/oyuncu/takım haritaları 10-15 ms+ ölçüldü (JSON ayrıştırma +
// 1000'lik sayfalar). Statik dosya kotasız ve CPU'suz. Tazelik: her deploy'da yeniden
// üretilir (push + günlük deploy hook).
//
// Supabase'e ulaşılamazsa Cloudflare'de build DURUR (eski sürüm yayında kalır, haritasız
// yeni sürüm çıkmaz); yerelde ortam değişkeni yoksa uyarıp atlar.
import { writeFile } from 'node:fs/promises'
import { loadEnv } from 'vite'
import sitemap from '../lib/sitemap.js'

const env = { ...loadEnv('production', process.cwd(), ''), ...process.env }
const CF = !!process.env.CF_PAGES

if (!env.VITE_SUPABASE_URL || !env.VITE_SUPABASE_ANON_KEY) {
  const mesaj = 'sitemap-uret: VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY yok'
  if (CF) throw new Error(mesaj)
  console.warn(`${mesaj} → site haritası üretilmedi`)
  process.exit(0)
}
env.SITE_URL ||= 'https://fextesports.com'

const TURLER = [null, 'static', 'ligler', 'news', 'matches', 'tournaments', 'teams', 'players']
const req = new Request(env.SITE_URL)

for (const tur of TURLER) {
  const dosya = tur ? `sitemap-${tur}.xml` : 'sitemap.xml'
  let res = await sitemap(req, env, tur)
  if (!res.ok) res = await sitemap(req, env, tur)   // geçici hataya bir şans daha
  if (!res.ok) throw new Error(`sitemap-uret: ${dosya} → ${res.status} ${await res.text()}`)
  const xml = await res.text()
  await writeFile(`dist/${dosya}`, xml)
  console.log(`sitemap-uret: ${dosya} (${(xml.match(/<loc>/g) || []).length} adres)`)
}
