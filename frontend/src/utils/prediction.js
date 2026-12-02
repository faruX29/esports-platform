import { deriveWinnerTeamId } from './matchResult'

// Tahmin belirsizliği — Elo modeli iki takımı başa baş gördüğünde (güven < %5)
// yanıltıcı "%52" gibi bir sayı göstermek yerine "başa baş" deriz (her yerde aynı terim).
// conf = |predA - predB| (olasılıklar ~toplam 1). prediction_confidence alanı
// varsa onu, yoksa predA/predB'den türetilmişini kullanırız.

export const PREDICTION_UNCERTAIN_MARGIN = 0.05

export function predictionConfidence(predA, predB, confidence) {
  if (confidence != null && Number.isFinite(Number(confidence))) {
    return Math.abs(Number(confidence))
  }
  const a = Number(predA)
  const b = Number(predB)
  if (!Number.isFinite(a) || !Number.isFinite(b)) return null
  const total = a + b
  if (total <= 0) return null
  return Math.abs(a - b) / total
}

// Model başa baş mı? (predA/predB null ise "belirsiz değil" — gösterecek tahmin yok)
export function isUncertainPrediction(predA, predB, confidence) {
  const conf = predictionConfidence(predA, predB, confidence)
  if (conf == null) return false
  return conf < PREDICTION_UNCERTAIN_MARGIN
}

// Fextopus bilerek tahmin yazmadı: S/A maçında taraflardan birinin <10 maçı var (büyük
// etkinlikte geçici adla açılan yeni takım kimliği; backend/etl/predict.py). Tahmin
// alanları NULL, geçmişi az takımlar tahmin_verisiz_takimlar'da. 50/50 "başa baş"
// gösterilmez: iki takım eşit gibi okunuyordu, yeni takım zayıf da olabilir.
export const VERI_YOK_METNI = 'Fextopus: yeterli veri yok'

export function tahminVeriYok(match) {
  if (!match || match.prediction_team_a != null) return false
  const t = match.tahmin_verisiz_takimlar
  return Array.isArray(t) && t.length > 0
}

/** Geçmişi az takımların adları ("PVISION" ya da "GOSH ve THE ONE" için dizi). */
export function verisizTakimAdlari(match) {
  if (!tahminVeriYok(match)) return []
  const ids = match.tahmin_verisiz_takimlar.map(Number)
  return [
    [match.team_a_id ?? match.team_a?.id, match.team_a?.name],
    [match.team_b_id ?? match.team_b?.id, match.team_b?.name],
  ].filter(([tid, ad]) => ad && ids.includes(Number(tid))).map(([, ad]) => ad)
}

/** Bitmiş maçta Fextopus'un favorisi kazandı mı? (isabet tanımıyla aynı: 50/50 sayılmaz) */
export function fextopusSonucu(match) {
  const a = Number(match.prediction_team_a), b = Number(match.prediction_team_b)
  if (!Number.isFinite(a) || !Number.isFinite(b) || a === b) return null
  const kazanan = deriveWinnerTeamId(match)
  if (kazanan == null) return null
  const favoriA = a > b
  return {
    favoriAd: (favoriA ? match.team_a?.name : match.team_b?.name) || 'Favori',
    oran: Math.round(Math.max(a, b) * 100),
    bildi: kazanan === Number(favoriA ? match.team_a_id : match.team_b_id),
    belirsiz: isUncertainPrediction(a, b, match.prediction_confidence),
  }
}
