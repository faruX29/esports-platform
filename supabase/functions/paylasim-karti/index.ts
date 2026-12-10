// paylasim-karti — önceden çizilmiş paylaşım kartını (og:image) Storage `paylasim`'e koyar.
// Çağıran: social/kart.py (GitHub Actions sync-matches.yml). Kimlik: x-cron-secret
// (PUSH_CRON_SECRET, send-push ve gorsel-yedek ile ortak; betik Vault'tan okur).
// Neden ayrı fonksiyon: GitHub'da servis anahtarı yok, buraya hazır geliyor.
//
// İstek: POST ?yol=mac/123-0a1b2c3d4e.jpg[&eski=mac/123-ffffffffff.jpg], gövde JPEG.
// `eski` aynı kaydın önceki kartı: yükleme başarılıysa silinir.
// DB'ye yazmaz (betik DATABASE_URL ile yazar). Kova ve sütunlar: backend/sql/paylasim_karti.sql.
import { createClient } from 'npm:@supabase/supabase-js@2.108.2'

const KOVA = 'paylasim'
const AZAMI_BAYT = 1024 * 1024
const YOL_RE = /^(mac\/\d{1,12}|haber\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-[0-9a-f]{10}\.jpg$/

function esit(a: string, b: string): boolean {
  if (a.length !== b.length) return false
  let fark = 0
  for (let i = 0; i < a.length; i++) fark |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return fark === 0
}

// "mac/123-abc.jpg" → "mac/123": eski dosya yalnız aynı kaydınsa silinir.
const kayit = (yol: string) => yol.slice(0, yol.lastIndexOf('-'))

Deno.serve(async (req) => {
  if (req.method !== 'POST') return new Response('yontem', { status: 405 })

  const beklenen = Deno.env.get('PUSH_CRON_SECRET') ?? ''
  const gelen = req.headers.get('x-cron-secret') ?? ''
  if (!beklenen || !esit(gelen, beklenen)) return new Response('yetkisiz', { status: 401 })

  const url = new URL(req.url)
  const yol = url.searchParams.get('yol') ?? ''
  const eski = url.searchParams.get('eski') ?? ''
  if (!YOL_RE.test(yol)) return new Response('yol', { status: 400 })
  if (eski && (!YOL_RE.test(eski) || kayit(eski) !== kayit(yol))) return new Response('eski', { status: 400 })

  const veri = new Uint8Array(await req.arrayBuffer())
  if (veri.byteLength === 0 || veri.byteLength > AZAMI_BAYT) return new Response('boyut', { status: 413 })
  if (veri[0] !== 0xff || veri[1] !== 0xd8 || veri[2] !== 0xff) return new Response('tur', { status: 415 })

  const db = createClient(
    Deno.env.get('SUPABASE_URL')!,
    Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!,
    { auth: { persistSession: false, autoRefreshToken: false } },
  )

  // Dosya adı içeriğin özetini taşır → aynı adla içerik değişmez, uzun önbellek güvenli.
  const { error } = await db.storage.from(KOVA).upload(yol, veri, {
    contentType: 'image/jpeg', upsert: true, cacheControl: '31536000',
  })
  if (error) {
    console.error('paylasim-karti: yukleme:', error.message)
    return Response.json({ hata: 'yukleme' }, { status: 500 })
  }

  if (eski && eski !== yol) {
    const { error: silHata } = await db.storage.from(KOVA).remove([eski])
    if (silHata) console.error('paylasim-karti: eski silinemedi:', silHata.message)
  }

  return Response.json({ yol })
})
