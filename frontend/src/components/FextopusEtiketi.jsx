import { Flame } from 'lucide-react'
import FextopusIcon from './FextopusIcon'
import { yazi } from '../theme'
import { VERI_YOK_METNI } from '../utils/prediction'

/**
 * FextopusEtiketi — maç kartlarında oran çubuğunun ortasındaki küçük
 * "Fextopus" etiketi: yüzdenin kimden geldiği görünsün (rapor 5 Kas, Adım 3).
 * Kartın kendisi link olabildiği için bu düz yazı; link değil.
 * belirsiz → "Fextopus · Başa baş", sicak → turuncu + alev (güven > %80),
 * veriYok → "Fextopus: yeterli veri yok" (S/A'da geçmişi az takım; utils/prediction.js).
 */
export default function FextopusEtiketi({ belirsiz = false, sicak = false, veriYok = false, boyut = 10 }) {
  const renk = sicak ? '#ff8c42' : 'var(--text-3)'
  return (
    <span
      title={veriYok ? 'Takımlardan birinin maç geçmişi tahmin için yetersiz' : 'Fextopus tahmini'}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 3,
        fontSize: yazi(boyut), fontWeight: 700, color: renk, lineHeight: 1, whiteSpace: 'nowrap',
      }}
    >
      <FextopusIcon size={boyut + 4} title="Fextopus tahmini" />
      {sicak && <Flame size={boyut} strokeWidth={2.5} aria-hidden="true" />}
      {veriYok ? VERI_YOK_METNI : `Fextopus${belirsiz ? ' · Başa baş' : ''}`}
    </span>
  )
}
