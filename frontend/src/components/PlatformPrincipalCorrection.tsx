import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useLanguage } from '../context/LanguageContext'
import { correctPlatformPrincipalReceipt, type JournalEntry } from '../services/accountingService'

export default function PlatformPrincipalCorrection({ entry }: { entry: JournalEntry }) {
  const { language } = useLanguage()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  if (!/^deposit-income:[a-z0-9_-]+:\d+$/i.test(entry.related_reference ?? '')) return null

  const arabic = language === 'ar'
  const title = arabic ? 'تصحيح سحب أصل الاستثمار' : 'Correct principal cashout'

  async function postCorrection() {
    setSaving(true)
    setError('')
    try {
      const result = await correctPlatformPrincipalReceipt(entry.id)
      navigate(`/activity/${result.journal_entry_id}`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : arabic ? 'تعذر تسجيل التصحيح' : 'Unable to post the correction')
      setSaving(false)
    }
  }

  return <section className="entry-details__receipt">
    <header>
      <h2>{title}</h2>
      <button type="button" disabled={saving} onClick={() => setOpen(!open)}>
        {open ? arabic ? 'إلغاء' : 'Cancel' : title}
      </button>
    </header>
    {open && <div className="entry-details__receipt-form">
      <p>{arabic ? 'يرحّل التصحيح بتاريخ اليوم ويخصم المبلغ من رصيد المنصة مع الإبقاء على إيداع البنك كما هو.' : 'Post a correction dated today that debits the platform balance and preserves the bank deposit.'}</p>
      <button type="button" disabled={saving} onClick={() => void postCorrection()}>
        {arabic ? 'رحّل التصحيح' : 'Post principal correction'}
      </button>
      {error && <p role="alert">{error}</p>}
    </div>}
  </section>
}
