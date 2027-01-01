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
  const [verifiedRows, setVerifiedRows] = useState('')
  const [result, setResult] = useState<Awaited<ReturnType<typeof reconcilePostedQueue>> | null>(null)

  async function reconcile(preview: boolean) {
    setBusy(true)
    setError('')
    try {
      const links = verifiedRows.trim() ? verifiedRows.trim().split(/\r?\n/).map(line => {
        const [operation, journal, extra] = line.trim().split(/\s+/)
        if (!/^\d+$/.test(operation) || !/^\d+$/.test(journal ?? '') || extra) {
          throw new Error(ar ? 'أدخل رقم الرسالة ورقم القيد في كل سطر.' : 'Enter the draft and journal IDs on each row.')
        }
        return {operation_id: Number(operation), journal_id: Number(journal)}
      }) : []
      setResult(await reconcilePostedQueue(from, to, preview, links))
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
    <details>
      <summary>{ar ? 'مطابقة قيود الإمارات المتحققة من الكشف' : 'Match Emirates card entries verified against a statement'}</summary>
      <label>{ar ? 'رقم الرسالة ثم رقم القيد، كل تطابق في سطر' : 'Enter the draft ID and journal ID, one pair per line'}
        <textarea dir="ltr" rows={4} value={verifiedRows} onChange={e => {setVerifiedRows(e.target.value); setResult(null)}} disabled={busy}/>
      </label>
    </details>
    <button type="button" onClick={() => void reconcile(true)} disabled={!valid || busy}>
      {ar ? 'معاينة مطابقة الدفتر' : 'Preview journal matches'}
    </button>
    {result && <p role="status">{verifiedRows.trim() ? (ar
      ? `التطابقات المتحقق منها ${result.matched}، المربوط بالدفتر ${result.linked}.`
      : `Verified matches ${result.matched}; linked ${result.linked}.`) : ar
      ? `المعلّق في الفترة ${result.pending}، التطابقات ${result.matched}، المربوط بالدفتر ${result.linked}، مسودات سداد الإمارات ${result.emirates_sadad} مقابل ${result.emirates_journals} قيد.`
      : `Pending in period ${result.pending}; matches ${result.matched}; linked ${result.linked}; Emirates SADAD drafts ${result.emirates_sadad} across ${result.emirates_journals} journals.`}</p>}
    {result && !verifiedRows.trim() && <p>{ar
      ? `قيود سداد الإمارات المرتبطة بالكيو ${result.emirates_linked_journals} من ${result.emirates_total_journals}، ومشتريات الإمارات المطابقة ${result.emirates_purchases}.`
      : `Emirates SADAD journals linked to the queue: ${result.emirates_linked_journals} of ${result.emirates_total_journals}; Emirates purchase matches: ${result.emirates_purchases}.`}</p>}
    {result && result.matched > 0 && result.linked === 0 && <button type="button" onClick={() => void reconcile(false)} disabled={!valid || busy}>
      {ar ? 'ربط المسودات بالقيد المرحّل' : 'Link matched drafts to journals'}
    </button>}
    {error && <p role="alert">{error}</p>}
  </details>
}
