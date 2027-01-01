import { useEffect, useMemo, useState, type FormEvent } from 'react'
import DateInput from '../components/DateInput'
import OperationForm from './OperationForm'
import { getBankAccounts, getFinancialSummary, recordCreditCardCashAdvance, type BankAccount, type CreditCardAccount } from '../services/accountingService'
import { postingReference, toLocalDateTime, useImportedOperationDraft } from '../hooks/useImportedOperationDraft'
import { useLanguage } from '../context/LanguageContext'

export default function CreditCardCashAdvanceOperation(){
  const {t}=useLanguage()
  const imported=useImportedOperationDraft()
  const [cards,setCards]=useState<CreditCardAccount[]>([])
  const [banks,setBanks]=useState<BankAccount[]>([])
  const [cardId,setCardId]=useState('')
  const [bankId,setBankId]=useState('')
  const [amount,setAmount]=useState(imported.draft?.amount==null?'':String(Math.abs(imported.draft.amount)))
  const [date,setDate]=useState(toLocalDateTime(imported.draft?.transaction_date))
  const [statementDate,setStatementDate]=useState('')
  const [description,setDescription]=useState(imported.draft?.description||'Credit card cash advance')
  const [message,setMessage]=useState('')
  const [busy,setBusy]=useState(true)
  useEffect(()=>{Promise.all([getFinancialSummary(),getBankAccounts()]).then(([summary,accounts])=>{setCards(summary.credit_cards);setBanks(accounts);const card=summary.credit_cards.find(item=>item.last4==='1170')??(summary.credit_cards.length===1?summary.credit_cards[0]:null);if(card)setCardId(String(card.id));const suffix=imported.draft?.description.match(/\*(\d{4})/)?.[1];const bank=accounts.find(item=>item.account_identifier.endsWith(suffix??'__'))??(accounts.length===1?accounts[0]:null);if(bank)setBankId(String(bank.id))}).catch(()=>setMessage(t('Unable to load accounts.'))).finally(()=>setBusy(false))},[imported.draft?.description,t])
  const selectedCard=useMemo(()=>cards.find(item=>String(item.id)===cardId),[cards,cardId])
  const selectedBank=useMemo(()=>banks.find(item=>String(item.id)===bankId),[banks,bankId])
  async function submit(event:FormEvent<HTMLFormElement>){event.preventDefault();setMessage('');setBusy(true);try{const result=await recordCreditCardCashAdvance({credit_card_id:Number(cardId),bank_account_id:Number(bankId),amount:Number(amount),transaction_date:new Date(date).toISOString(),card_included_in_statement_on:statementDate||undefined,description});await imported.confirm(postingReference(result,'credit-card-cash-advance'),'CREDIT_CARD',Number(cardId));setMessage(t('Credit card deposit posted successfully.'))}catch(reason){setMessage(t(reason instanceof Error?reason.message:'Unable to post the credit card deposit.'))}finally{setBusy(false)}}
  return <OperationForm title={t('Credit Card Deposit')} onSubmit={submit}>
    <div className="standard-operation__grid">
      <label><span>{t('Source Credit Card')}</span><select value={cardId} onChange={event=>setCardId(event.target.value)} disabled={busy}><option value="">{t('Select Credit Card')}</option>{cards.map(card=><option value={card.id} key={card.id}>{card.card_name} •• {card.last4}</option>)}</select></label>
      <label><span>{t('Destination Bank Account')}</span><select value={bankId} onChange={event=>setBankId(event.target.value)} disabled={busy}><option value="">{t('Select Destination Bank Account')}</option>{banks.map(bank=><option value={bank.id} key={bank.id}>{bank.bank_name} · {bank.account_name} · {bank.account_identifier}</option>)}</select></label>
      <label><span>{t('Amount')}</span><input type="number" min="0.01" step="0.01" value={amount} onChange={event=>setAmount(event.target.value)}/></label>
      <label><span>{t('Transaction Date')}</span><DateInput type="datetime-local" value={date} onChange={event=>setDate(event.target.value)}/></label>
      <label><span>{t('Description')}</span><input value={description} onChange={event=>setDescription(event.target.value)}/></label>
      <label><span>{t('Card statement already including this transfer (optional)')}</span><DateInput value={statementDate} onChange={event=>setStatementDate(event.target.value)}/></label>
    </div>
    <p>{selectedCard&&selectedBank?`${selectedCard.card_name} •• ${selectedCard.last4} → ${selectedBank.account_name}`:''}</p>
    <div className="income-operation__actions"><span>{message}</span><button type="submit" disabled={busy||!cardId||!bankId||!amount||!date}>{t('Post Credit Card Deposit')}</button></div>
  </OperationForm>
}
