import { useState } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { setHistoricalCardOpening } from '../services/accountingService'

export default function HistoricalCardOpening({ cardId, zeroOpeningDate, onPosted }: {
  cardId: number; zeroOpeningDate?: string | null; onPosted: () => void
}) {
  const { language } = useLanguage()
  const ar = language === 'ar'
  const [date, setDate] = useState('')
  const [balance, setBalance] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<Awaited<ReturnType<typeof setHistoricalCardOpening>> | null>(null)

  if (zeroOpeningDate) {
    return <p className="card-payment-history__panel" role="status">
      {ar ? `الرصيد الافتتاحي المعتمد ${zeroOpeningDate} · ٠٫٠٠ ريال` : `Opening recorded ${zeroOpeningDate} · 0.00 SAR`}
    </p>
  }

  async function submit(preview: boolean) {
    setBusy(true)
    setError('')
    try {
      const next = await setHistoricalCardOpening(cardId, date, balance, preview)
      setResult(next)
      if (!preview) onPosted()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to record opening balance.')
    } finally {
      setBusy(false)
    }
  }

  return <details className="card-payment-history__panel">
    <summary>{ar ? 'تأكيد الرصيد الافتتاحي من الكشف' : 'Confirm historical opening balance'}</summary>
    <label>
      {ar ? 'تاريخ الافتتاح (YYYY-MM-DD)' : 'Opening date (YYYY-MM-DD)'}
      <input dir="ltr" value={date} placeholder="YYYY-MM-DD" disabled={busy} onChange={e => { setDate(e.target.value); setResult(null) }}/>
    </label>
    <label>
      {ar ? 'الرصيد الافتتاحي (ريال)' : 'Opening balance (SAR)'}
      <input dir="ltr" inputMode="decimal" value={balance} disabled={busy} onChange={e => { setBalance(e.target.value); setResult(null) }}/>
    </label>
    <button type="button" disabled={busy || !/^\d{4}-\d{2}-\d{2}$/.test(date) || !/^\d+(\.\d{1,2})?$/.test(balance)}
      onClick={() => void submit(true)}>{ar ? 'معاينة الرصيد الافتتاحي' : 'Preview opening balance'}</button>
    {result && <p role="status">{ar
      ? `${result.status === 'recorded' ? 'تم تسجيل الافتتاح' : 'جاهز للتسجيل'} ${result.opening_date} · ${result.opening_balance} ريال. المديونية الحالية ${result.current_balance} ريال.`
      : `${result.status === 'recorded' ? 'Opening recorded' : 'Ready to record'} ${result.opening_date} · ${result.opening_balance} SAR. Current debt ${result.current_balance} SAR.`}</p>}
    {result?.status === 'ready' && <button type="button" disabled={busy} onClick={() => void submit(false)}>
      {ar ? 'تسجيل الافتتاح' : 'Record opening balance'}
    </button>}
    {error && <p role="alert">{error}</p>}
  </details>
}
