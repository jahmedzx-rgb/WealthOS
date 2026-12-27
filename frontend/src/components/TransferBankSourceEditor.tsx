import { useState, type FormEvent } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { correctCardCashPairBank, correctTransferBankSource, getBankAccounts, getJournalEntry, type BankAccount, type JournalEntry } from '../services/accountingService'

export default function TransferBankSourceEditor({entry,onSaved}:{entry:JournalEntry;onSaved:(entry:JournalEntry)=>void}) {
  const {t}=useLanguage()
  const [open,setOpen]=useState(false)
  const [banks,setBanks]=useState<BankAccount[]>([])
  const [previous,setPrevious]=useState('')
  const [corrected,setCorrected]=useState('')
  const [evidence,setEvidence]=useState('')
  const [repayment,setRepayment]=useState('')
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [saved,setSaved]=useState(false)
  const cashPair=/^credit-card-cash-advance:\d+:bank:(\d+)$/.exec(entry.related_reference??'')
  const eligibleTransfer=/^account-transfer:imported:\d+$/.test(entry.related_reference??'')&&
    entry.lines.length===2&&entry.lines.some(line=>line.account_code===1120&&Number(line.credit)>0)&&
    entry.lines.some(line=>line.account_code===1130&&Number(line.debit)>0)
  const alreadyCorrected=entry.description_edits?.some(edit=>edit.new_description.startsWith('Transfer bank source corrected · ')||edit.new_description.startsWith('Card cash pair bank corrected · '))
  if((!eligibleTransfer&&!cashPair)||alreadyCorrected&&!saved)return null

  async function showEditor() {
    setOpen(true)
    setMessage('')
    if (cashPair) setPrevious(cashPair[1])
    try{setBanks(await getBankAccounts())}catch{setMessage(t('Unable to load bank accounts.'))}
  }

  async function submit(event:FormEvent) {
    event.preventDefault()
    if(busy||saved||!previous||!corrected||previous===corrected||evidence.trim().length<3||(cashPair&&!/^\d+$/.test(repayment)))return
    setBusy(true)
    setMessage('')
    try{
      const payload={
        previous_bank_account_id:Number(previous),corrected_bank_account_id:Number(corrected),statement_reference:evidence.trim(),
      }
      const result=cashPair?await correctCardCashPairBank(entry.id,{...payload,repayment_entry_id:Number(repayment)}):await correctTransferBankSource(entry.id,payload)
      setSaved(true)
      setOpen(false)
      setMessage(t(cashPair?'Card cash pair corrected.':'Transfer source corrected.'))
      onSaved(await getJournalEntry(entry.id).catch(()=>({...entry,description:result.description})))
    }catch(error){setMessage(error instanceof Error?error.message:t('Unable to correct the transfer source.'))}
    finally{setBusy(false)}
  }

  const options=banks.map(bank=><option key={bank.id} value={bank.id}>{bank.bank_name} · {bank.account_name} · {bank.account_identifier.replace(/\D/g,'').slice(-4)}</option>)
  return <section className="entry-details__receipt">
    <header><div><h2>{t(cashPair?'Card cash pair bank account':'Transfer bank source')}</h2><p>{t(cashPair?'Correct the bank account on a matching cash advance and repayment.':'Use the statement to correct which bank account was debited. The original journal and investment cash are preserved.')}</p></div>
      {!saved&&<button type="button" disabled={busy} onClick={()=>open?setOpen(false):void showEditor()}>{t(open?'Cancel':cashPair?'Correct card cash pair':'Correct bank source')}</button>}
    </header>
    {open&&<form className="entry-details__receipt-form" onSubmit={event=>void submit(event)}>
      <label><span>{t(cashPair?'Original bank account':'Originally debited account')}</span><select disabled={Boolean(cashPair)} value={previous} onChange={event=>setPrevious(event.target.value)}><option value="">{t('Select Account')}</option>{options}</select></label>
      <label><span>{t('Correct bank account')}</span><select value={corrected} onChange={event=>setCorrected(event.target.value)}><option value="">{t('Select Account')}</option>{options}</select></label>
      {cashPair&&<label><span>{t('Repayment journal number')}</span><input inputMode="numeric" value={repayment} onChange={event=>setRepayment(event.target.value.replace(/\D/g,''))}/></label>}
      <label><span>{t('Statement reference')}</span><input value={evidence} maxLength={100} onChange={event=>setEvidence(event.target.value)}/></label>
      <button type="submit" disabled={busy||!previous||!corrected||previous===corrected||evidence.trim().length<3||(Boolean(cashPair)&&!repayment)}>{t(busy?'Saving…':cashPair?'Save card cash pair correction':'Save source correction')}</button>
    </form>}
    {message&&<p role="status">{message}</p>}
  </section>
}
