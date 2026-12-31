import { useState } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { reconcileHistoricalCardPayments } from '../services/accountingService'

export default function HistoricalCardPayments({ cardId, onPosted }: { cardId: number; onPosted: () => void }) {
  const { language } = useLanguage()
  const ar = language === 'ar'
  const [source, setSource] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<Awaited<ReturnType<typeof reconcileHistoricalCardPayments>> | null>(null)

  async function reconcile(preview: boolean) {
    setBusy(true)
    setError('')
    try {
      const payments = source.trim().split(/\r?\n/).map(line => {
        const [source_last4, paid_on, received_on, amount, ...extra] = line.split('\t')
        if (!source_last4 || !paid_on || !received_on || !amount || extra.length) {
          throw new Error(ar ? 'أدخل أربعة حقول مفصولة بعلامة تبويب في كل سطر.' : 'Enter four tab-separated fields per row.')
        }
        return { source_last4, paid_on, received_on, amount }
      })
      const next = await reconcileHistoricalCardPayments(cardId, payments, preview)
      setResult(next)
      if (!preview) onPosted()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to reconcile payments.')
    } finally {
      setBusy(false)
    }
  }

  const rows = result?.rows ?? []
  const ready = rows.filter(row => row.status === 'ready')
  const posted = rows.filter(row => row.status === 'posted')
  const existing = rows.filter(row => row.status === 'already_recorded')
  const held = rows.filter(row => !['ready', 'posted', 'already_recorded'].includes(row.status))
  const total = (posted.length ? posted : ready).reduce((sum, row) => sum + Number(row.amount), 0)
  const heldLabels: Record<string, string> = {
    review_existing: ar ? 'قيد مطابق يحتاج مراجعة' : 'Matching journal needs review',
    needs_statement: ar ? 'يحتاج كشفًا يغطي السداد' : 'Needs a statement covering the payment',
    needs_source: ar ? 'بطاقة السداد غير محددة' : 'Funding card is unconfirmed',
    closed_period: ar ? 'فترة محاسبية مغلقة' : 'Closed accounting period',
  }

  return <details className="card-payment-history__panel">
    <summary>{ar ? 'مطابقة سدادات البطاقات السابقة' : 'Reconcile historical card payments'}</summary>
    <label>
      {ar ? 'بطاقة السداد (آخر أربعة أرقام)، تاريخ الدفع، تاريخ وصوله، المبلغ' : 'Source last four, paid date, receipt date, amount'}
      <textarea aria-label={ar ? 'سطور السدادات' : 'Payment match rows'} rows={5} dir="ltr" value={source} disabled={busy}
        onChange={event => { setSource(event.target.value); setResult(null) }}/>
    </label>
    <button type="button" disabled={!source.trim() || busy} onClick={() => void reconcile(true)}>
      {ar ? 'معاينة السدادات' : 'Preview payment matches'}
    </button>
    {result && <p role="status">{ar
      ? `جاهز ${ready.length}، مرحّل ${posted.length}، مسجّل سابقًا ${existing.length}، معلّق ${held.length}، المجموع ${total.toFixed(2)} ريال.`
      : `Ready ${ready.length}, posted ${posted.length}, already recorded ${existing.length}, held ${held.length}. Total ${total.toFixed(2)} SAR.`}</p>}
    {ready.length > 0 && <button type="button" disabled={busy} onClick={() => void reconcile(false)}>
      {ar ? 'ترحيل السدادات المؤكدة' : 'Post ready payments'}
    </button>}
    {held.length > 0 && <ul>{held.map(row => <li key={`${row.source_last4}-${row.paid_on}-${row.amount}`}>
      {row.paid_on} · •• {row.source_last4} · {row.amount} · {heldLabels[row.status]}{row.journal_entry_id ? ` · JE-${row.journal_entry_id}` : ''}
    </li>)}</ul>}
    {error && <p role="alert">{error}</p>}
  </details>
}
