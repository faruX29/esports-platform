// OTOMATİK ÜRETİLİR (scripts/basliklar-uret.mjs) — elle düzenleme; kaynak public/_headers.
// Cloudflare _headers'ı Functions yanıtlarına uygulamaz; functions/_middleware.js bunları basar.
export const GENEL_BASLIKLAR = {
  "X-Frame-Options": "DENY",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "Content-Security-Policy": "default-src 'self'; script-src 'self' 'sha256-tN5pO53t7LOaa/5H4PLf1EMpVyRt8oZE5Zi4DIbqKpE=' 'sha256-UnnFutmKLoOJ1no8lJ0DGA51HvEojidVquV+/jfQG0w=' https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob: https:; connect-src 'self' https://owepdnaivhrpadapbtxb.supabase.co wss://owepdnaivhrpadapbtxb.supabase.co https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com https://player.twitch.tv; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
}

export const YOL_BASLIKLARI = {
  "/.well-known/apple-app-site-association": {
    "Content-Type": "application/json"
  },
  "/login": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/register": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/forgot-password": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/reset-password": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/settings": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/search": {
    "X-Robots-Tag": "noindex, follow"
  },
  "/scout": {
    "X-Robots-Tag": "noindex, follow"
  }
}
