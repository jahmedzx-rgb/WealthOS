import { useState } from 'react'
import { useLanguage } from '../context/LanguageContext'
import {
  correctArchivedCardRecipient, getCardsForStatementReconciliation, getJournalEntry,
  type CreditCardAccount, type JournalEntry,
} from '../services/accountingService'

export default function ArchivedCardRecipientEditor({entry, onSaved}: {
  entry: JournalEntry
  onSaved: (entry: JournalEntry) => void
}) {
  const { t } = useLanguage()
  const [cards, setCards] = useState<CreditCardAccount[] | null>(null)
  const [recipient, setRecipient] = useState('')
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState('')
  const reference = entry.related_reference?.match(/^credit-card-sadad:(\d+):(\d+)$/)
  if (!reference) return null
  const [, sourceId, targetId] = reference
  const currentRecipient = cards?.find(card => String(card.id) === targetId)
  const eligible = cards?.filter(card => card.is_history_only && ![sourceId, targetId].includes(String(card.id))) ?? []
  async function open() {
    setWorking(true)
    try {
      setCards(await getCardsForStatementReconciliation())
    } catch (error) {
      setMessage(error instanceof Error ? t(error.message) : t('Unable to load cards.'))
    } finally {
      setWorking(false)
    }
  }
  async function save() {
    setWorking(true)
    setMessage('')
    try {
      await correctArchivedCardRecipient(entry.id, Number(targetId), Number(recipient))
      onSaved(await getJournalEntry(entry.id))
      setCards(null)
      setRecipient('')
      setMessage(t('Payment recipient corrected.'))
    } catch (error) {
      setMessage(error instanceof Error ? t(error.message) : t('Unable to correct the payment.'))
    } finally {
      setWorking(false)
    }
  }
  return <section className="entry-details__receipt">
    <header>
      <h2>{t('Payment recipient')}</h2>
      {cards === null && <button type="button" disabled={working} onClick={() => void open()}>{t('Correct historical recipient')}</button>}
    </header>
    {cards !== null && <div className="entry-details__category-editor">
      <label><span>{t('Current recipient')}</span> {currentRecipient?.issuer_bank} •• {currentRecipient?.last4}</label>
      <select aria-label={t('Verified historical recipient')} value={recipient} onChange={event => setRecipient(event.target.value)}>
        <option value="">{t('Select Credit Card')}</option>
        {eligible.map(card => <option key={card.id} value={card.id}>{card.issuer_bank} · {card.card_name} •• {card.last4}</option>)}
      </select>
      <button type="button" disabled={working || !recipient} onClick={() => void save()}>{t('Save recipient correction')}</button>
    </div>}
    {message && <p role="status">{message}</p>}
  </section>
}
