import { useState } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { reconcileHistoricalCardPurchases, type HistoricalCardPurchase, type HistoricalCardPurchaseResult } from '../services/accountingService'

export default function HistoricalCardPurchases({ cardId, onPosted }: { cardId: number; onPosted: () => void }) {
  const { language } = useLanguage()
  const [source, setSource] = useState('')
  const [result, setResult] = useState<HistoricalCardPurchaseResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ar = language === 'ar'

  async function reconcile(preview: boolean) {
    setBusy(true)
    setError('')
    try {
      const purchases: HistoricalCardPurchase[] = source.trim().split(/\r?\n/).map(line => {
        const [purchased_on, posted_on, amount, merchant, occurrence = '1', ...extra] = line.split('\t')
        if (!purchased_on || !posted_on || !amount || !merchant || extra.length) {
          throw new Error(ar ? 'تأكد من الحقول المفصولة بعلامة تبويب في كل سطر.' : 'Check the tab-separated fields on each row.')
        }
        return { purchased_on, posted_on, amount, merchant, occurrence: Number(occurrence) }
      })
      setResult(await reconcileHistoricalCardPurchases(cardId, purchases, preview))
      if (!preview) onPosted()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to reconcile purchases')
    } finally {
      setBusy(false)
    }
  }

  const pending = result?.rows.filter(row => row.status === 'ready') ?? []
  const posted = result?.rows.filter(row => row.status === 'posted') ?? []
  const held = result?.rows.filter(row => row.status === 'review_existing' || row.status === 'closed_period') ?? []
  const existing = result?.rows.filter(row => row.status === 'already_recorded').length ?? 0
  const total = (pending.length ? pending : posted).reduce((sum, row) => sum + Number(row.amount), 0)

  return <details className="card-payment-history__panel">
    <summary>{ar ? 'مطابقة المشتريات قبل الرصيد الافتتاحي' : 'Reconcile purchases before opening balance'}</summary>
    <label>
      <span>{ar ? 'ملف سطور كشف البطاقة' : 'Card statement rows file'}</span>
      <input type="file" accept=".tsv,.txt" disabled={busy} onChange={event => {
        const file = event.target.files?.[0]
        if (file) void file.text().then(text => { setSource(text); setResult(null); setError('') })
          .catch(() => setError(ar ? 'تعذرت قراءة الملف.' : 'Unable to read the file.'))
      }} />
    </label>
    <label>
      <span>{ar ? 'تاريخ الشراء، تاريخ الترحيل البنكي، المبلغ، التاجر، وتكرار السطر إن وجد' : 'Purchase date, bank posting date, amount, merchant, and row occurrence if repeated'}</span>
      <textarea aria-label={ar ? 'سطور كشف البطاقة' : 'Card statement rows'} dir="ltr" rows={6} value={source} disabled={busy}
        onChange={event => { setSource(event.target.value); setResult(null) }} />
    </label>
    <button type="button" disabled={busy || !source.trim()} onClick={() => void reconcile(true)}>{ar ? 'معاينة المطابقة' : 'Preview reconciliation'}</button>
    {result && <p role="status">
      {ar ? `جاهز ${pending.length}، مرحّل ${posted.length}، مسجل سابقًا ${existing}، للمراجعة ${held.length}. المجموع ${total.toFixed(2)} ريال.`
        : `Ready ${pending.length}, posted ${posted.length}, already recorded ${existing}, held ${held.length}. Total ${total.toFixed(2)} SAR.`}
    </p>}
    {held.length > 0 && <ul>{held.map((row, i) => <li key={i}>{row.date} · {row.merchant} · {row.amount}</li>)}</ul>}
    {pending.length > 0 && <button type="button" disabled={busy} onClick={() => void reconcile(false)}>
      {ar ? 'ترحيل المشتريات الجاهزة' : 'Post ready purchases'}
    </button>}
    {error && <p role="alert">{error}</p>}
  </details>
}
