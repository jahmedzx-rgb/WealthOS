import { useState, type FormEvent } from 'react'
import { useLanguage } from '../context/LanguageContext'
import { correctTransferBankSource, getBankAccounts, getJournalEntry, type BankAccount, type JournalEntry } from '../services/accountingService'

export default function TransferBankSourceEditor({entry,onSaved}:{entry:JournalEntry;onSaved:(entry:JournalEntry)=>void}) {
  const {t}=useLanguage()
  const [open,setOpen]=useState(false)
  const [banks,setBanks]=useState<BankAccount[]>([])
  const [previous,setPrevious]=useState('')
  const [corrected,setCorrected]=useState('')
  const [evidence,setEvidence]=useState('')
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [saved,setSaved]=useState(false)
  const eligible=/^account-transfer:imported:\d+$/.test(entry.related_reference??'')&&
    entry.lines.length===2&&entry.lines.some(line=>line.account_code===1120&&Number(line.credit)>0)&&
    entry.lines.some(line=>line.account_code===1130&&Number(line.debit)>0)
  const alreadyCorrected=entry.description_edits?.some(edit=>edit.new_description.startsWith('Transfer bank source corrected · '))
  if(!eligible||alreadyCorrected&&!saved)return null

  async function showEditor() {
    setOpen(true)
    setMessage('')
    try{setBanks(await getBankAccounts())}catch{setMessage(t('Unable to load bank accounts.'))}
  }

  async function submit(event:FormEvent) {
    event.preventDefault()
    if(busy||saved||!previous||!corrected||previous===corrected||evidence.trim().length<3)return
    setBusy(true)
    setMessage('')
    try{
      const result=await correctTransferBankSource(entry.id,{
        previous_bank_account_id:Number(previous),corrected_bank_account_id:Number(corrected),statement_reference:evidence.trim(),
      })
      setSaved(true)
      setOpen(false)
      setMessage(t('Transfer source corrected.'))
      onSaved(await getJournalEntry(entry.id).catch(()=>({...entry,description:result.description})))
    }catch(error){setMessage(error instanceof Error?error.message:t('Unable to correct the transfer source.'))}
    finally{setBusy(false)}
  }

  const options=banks.map(bank=><option key={bank.id} value={bank.id}>{bank.bank_name} · {bank.account_name} · {bank.account_identifier.replace(/\D/g,'').slice(-4)}</option>)
  return <section className="entry-details__receipt">
    <header><div><h2>{t('Transfer bank source')}</h2><p>{t('Use the statement to correct which bank account was debited. The original journal and investment cash are preserved.')}</p></div>
      {!saved&&<button type="button" disabled={busy} onClick={()=>open?setOpen(false):void showEditor()}>{t(open?'Cancel':'Correct bank source')}</button>}
    </header>
    {open&&<form className="entry-details__receipt-form" onSubmit={event=>void submit(event)}>
      <label><span>{t('Originally debited account')}</span><select value={previous} onChange={event=>setPrevious(event.target.value)}><option value="">{t('Select Account')}</option>{options}</select></label>
      <label><span>{t('Correct bank account')}</span><select value={corrected} onChange={event=>setCorrected(event.target.value)}><option value="">{t('Select Account')}</option>{options}</select></label>
      <label><span>{t('Statement reference')}</span><input value={evidence} maxLength={100} onChange={event=>setEvidence(event.target.value)}/></label>
      <button type="submit" disabled={busy||!previous||!corrected||previous===corrected||evidence.trim().length<3}>{t(busy?'Saving…':'Save source correction')}</button>
    </form>}
    {message&&<p role="status">{message}</p>}
  </section>
}
