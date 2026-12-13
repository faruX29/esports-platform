# ⚡ feXt
### *Türkçe espor veri sitesi — [fextesports.com](https://fextesports.com)*

feXt, VALORANT, CS2 ve League of Legends için **PandaScore API** üzerinden gelen espor verilerini işleyen; maçlar, skorlar, turnuva ağaçları, takım/oyuncu sayfaları, Türkçe haberler ve **Fextopus** maç tahminleri sunan bir veri sitesidir.

![Python](https://img.shields.io/badge/Python-3.11-blue?style=for-the-badge&logo=python)
![React](https://img.shields.io/badge/React-18-61DAFB?style=for-the-badge&logo=react)
![Supabase](https://img.shields.io/badge/Supabase-Database-green?style=for-the-badge&logo=supabase)
![Vite](https://img.shields.io/badge/Vite-5.0-646CFF?style=for-the-badge&logo=vite)

---

## 🚀 Öne Çıkan Özellikler

### 🧠 AI News Engine
* **Dinamik İçerik:** Maç sonuçlarına göre "Sürpriz Galibiyet" veya "Haftanın Maçı" temalı haber özetleri üretir.
* **Tier Önceliği:** Tier S ve A turnuvalar otomatik olarak manşete (Hero) taşınır.
* **Akıllı Filtreleme:** Oyuna özel haber akışı ve son 24 saat odaklı taze içerik motoru.

### 🕵️ Player Scout Engine (v2)
* **Bireysel Metrikler:** Takım ortalamasından bağımsız K/D, HS% ve Impact Score analizi.
* **Dinamik Roller:** LoL (Lane), Valo/CS2 (Role) bazlı akıllı filtreleme sistemi.
* **Karşılaştırma:** İki oyuncuyu yan yana getiren interaktif "Compare Mode".

### 🏆 Pro Tournament Brackets
* **Double Elimination:** Üst (Upper) ve Alt (Lower) bracket ayrımı.
* **Hibrit Görünüm:** Playoff'lar için ağaç (Bracket), grup aşamaları için Liste (ListView) görünümü.
* **SVG Connectors:** Kazanan yollarını (Winner Path) vurgulayan dinamik bağlantı çizgileri.

---

## 🛠️ Teknik Mimari

* **Backend:** Python 3.11 tabanlı ETL Pipeline. 
* **Frontend:** React 18 + Vite. Merkezi state yönetimi için Context API.
* **Veritabanı:** Supabase (PostgreSQL) + RLS Güvenlik katmanı.

---

## 🚀 Hızlı Başlangıç (Local Setup)

### Frontend
```bash
cd frontend
npm install
npm run dev

\### Backend

\- cd backend

\- Install dependencies

\- Run: python run.py --all-games --limit 50




\## 🤖 Automation



GitHub Actions syncs matches automatically every 15 minutes.



\## 👨‍💻 Author



Ömer Faruk Selçuk - Computer Engineering Student, Karabük University



\## 📄 License

**GNU AGPL-3.0** — see [LICENSE](LICENSE).

You are free to use, modify and redistribute this code. If you run a modified
version as a network service, you must publish your modified source as well.

\## 🙏 Data attribution

- **Liquipedia** — transfer and roster data, used under
  [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/).
  Credited in-app next to the data it powers. https://liquipedia.net
- **PandaScore** — match, team and tournament data. https://pandascore.co
