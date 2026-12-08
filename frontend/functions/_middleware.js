/**
 * Cloudflare Pages Functions giriş noktası (9 Ara 2026'da Vercel'den taşındı).
 *
 * Yalnız `public/_routes.json` include listesindeki yollarda koşar; geri kalan her
 * istek (JS, CSS, görsel, SPA kabuğu) statik ve kotasız. Buradaki her istek
 * Functions kotasından yer (ücretsiz plan: günde 100 bin, 00:00 UTC'de sıfırlanır;
 * istek başına 10 ms CPU — Supabase'i beklemek CPU sayılmaz).
 *
 * Kota biterse projede "Fail open" açık olmalı: o zaman botlar da statik kabuğu
 * alır, insanlar hiçbir şey fark etmez.
 *
 * Bot → lib/botHtml.js HTML'i, insan → statik SPA kabuğu. Site haritaları burada DEĞİL:
 * derlemede statik üretilir (scripts/sitemap-uret.mjs), 10 ms CPU'ya sığmıyorlar.
 */
import botHtml from '../lib/botHtml.js'

export async function onRequest(context) {
  const { request, env, next } = context
  const url = new URL(request.url)

  let res
  try {
    res = await botHtml(request, env, () => next())
  } catch {
    res = await next()
  }

  // İkinci alan adı (proje.pages.dev ve önizleme dalları) dizine girmesin.
  // Statik yanıtlara `_headers` basıyor; burada üretilen HTML'e de gerekli.
  if (url.hostname.endsWith('.pages.dev')) {
    res = new Response(res.body, res)
    res.headers.set('X-Robots-Tag', 'noindex, nofollow')
  }
  return res
}
