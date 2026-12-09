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
import { GENEL_BASLIKLAR, YOL_BASLIKLARI } from '../lib/guvenlikBasliklari.js'

export async function onRequest(context) {
  const { request, env, next } = context
  const url = new URL(request.url)

  let res
  try {
    res = await botHtml(request, env, () => next())
  } catch {
    res = await next()
  }

  // Cloudflare `_headers`'ı yalnız statik yanıtlara uygular; buradan dönen her yanıta
  // (insana giden SPA kabuğu dahil) CSP ve güvenlik başlıklarını biz basarız. Kaynak yine
  // public/_headers (derlemede scripts/basliklar-uret.mjs üretir). Yanıtın kendi başlığı
  // (ör. 404'ün X-Robots-Tag'i) varsa ezilmez. Hata olursa yanıt başlıksız gider, site düşmez.
  try {
    res = new Response(res.body, res)
    const ekle = basliklar => {
      for (const [ad, deger] of Object.entries(basliklar || {})) {
        if (!res.headers.has(ad)) res.headers.set(ad, deger)
      }
    }
    ekle(GENEL_BASLIKLAR)
    ekle(YOL_BASLIKLARI[url.pathname])
    // İkinci alan adı (proje.pages.dev ve önizleme dalları) dizine girmesin.
    if (url.hostname.endsWith('.pages.dev')) res.headers.set('X-Robots-Tag', 'noindex, nofollow')
  } catch { /* başlıksız yanıt, sayfasız yanıttan iyidir */ }
  return res
}
