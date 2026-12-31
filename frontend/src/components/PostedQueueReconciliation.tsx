import { useState } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { reconcilePostedQueue } from '../services/importReviewService'

export default function PostedQueueReconciliation({ onLinked }: { onLinked: () => void }) {
  const { language } = useLanguage()
  const ar = language === 'ar'
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<Awaited<ReturnType<typeof reconcilePostedQueue>> | null>(null)

  async function reconcile(preview: boolean) {
    setBusy(true)
    setError('')
    try {
      setResult(await reconcilePostedQueue(from, to, preview))
      if (!preview) onLinked()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to reconcile posted operations.')
    } finally {
      setBusy(false)
    }
  }

  const datePattern = /^\d{4}-\d{2}-\d{2}$/
  const valid = datePattern.test(from) && datePattern.test(to) && from <= to
  return <details className="review-queue__file-manager">
    <summary>{ar ? 'مطابقة المسودات مع الدفتر' : 'Match drafts to posted journals'}</summary>
    <label>{ar ? 'من تاريخ' : 'Reconciliation start date'}
      <input dir="ltr" value={from} placeholder="YYYY-MM-DD" onChange={e => { setFrom(e.target.value); setResult(null) }} disabled={busy}/>
    </label>
    <label>{ar ? 'إلى تاريخ' : 'Reconciliation end date'}
      <input dir="ltr" value={to} placeholder="YYYY-MM-DD" onChange={e => { setTo(e.target.value); setResult(null) }} disabled={busy}/>
    </label>
    <button type="button" onClick={() => void reconcile(true)} disabled={!valid || busy}>
      {ar ? 'معاينة مطابقة الدفتر' : 'Preview journal matches'}
    </button>
    {result && <p role="status">{ar
      ? `المعلّق في الفترة ${result.pending}، التطابقات ${result.matched}، المربوط بالدفتر ${result.linked}، مسودات سداد الإمارات ${result.emirates_sadad} مقابل ${result.emirates_journals} قيد.`
      : `Pending in period ${result.pending}; matches ${result.matched}; linked ${result.linked}; Emirates SADAD drafts ${result.emirates_sadad} across ${result.emirates_journals} journals.`}</p>}
    {result && <p>{ar
      ? `قيود سداد الإمارات المرتبطة بالكيو ${result.emirates_linked_journals} من ${result.emirates_total_journals}، ومشتريات الإمارات المطابقة ${result.emirates_purchases}.`
      : `Emirates SADAD journals linked to the queue: ${result.emirates_linked_journals} of ${result.emirates_total_journals}; Emirates purchase matches: ${result.emirates_purchases}.`}</p>}
    {result && result.matched > 0 && result.linked === 0 && <button type="button" onClick={() => void reconcile(false)} disabled={!valid || busy}>
      {ar ? 'ربط المسودات بالقيد المرحّل' : 'Link matched drafts to journals'}
    </button>}
    {error && <p role="alert">{error}</p>}
  </details>
}
