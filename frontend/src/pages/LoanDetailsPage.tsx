import { CalendarDays, CheckCircle2, Landmark, ReceiptText } from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { useParams } from 'react-router-dom'
import FormattedMoney from '../components/ui/FormattedMoney'
import PageHeader from '../components/ui/PageHeader'
import DateInput from '../components/DateInput'
import { useCurrency } from '../context/CurrencyContext'
import { useLanguage } from '../context/LanguageContext'
import { getBankAccounts, getLoans, getLoanPayments, getPrivateLoanHistory, reconcileLoanStatement, type BankAccount, type Loan, type LoanPayment, type PrivateLoanEvent } from '../services/accountingService'
import { displayLocale, formatDisplayInteger, formatDisplayPercent } from '../utils/localeFormat'
import { projectedEarlySettlement } from '../utils/loanProjection'
import './LoanDetailsPage.css'
import './LoanDetailsTypography.css'

function addMonths(dateValue:string, months:number, preferredDay?:number) {
  const [year,month,day]=dateValue.split('-').map(Number)
  const target=new Date(Date.UTC(year,month-1+months,1))
  const lastDay=new Date(Date.UTC(target.getUTCFullYear(),target.getUTCMonth()+1,0)).getUTCDate()
  target.setUTCDate(Math.min(preferredDay??day,lastDay))
  return target
}

export default function LoanDetailsPage(){
  const {loanId}=useParams()
  const [loan,setLoan]=useState<Loan|null>(null)
  const [history,setHistory]=useState<PrivateLoanEvent[]>([])
  const [payments,setPayments]=useState<LoanPayment[]>([])
  const [loading,setLoading]=useState(true)
  const [statementOpen,setStatementOpen]=useState(false)
  const [statementBusy,setStatementBusy]=useState(false)
  const [statementStatus,setStatementStatus]=useState('')
  const [banks,setBanks]=useState<BankAccount[]>([])
  const [statement,setStatement]=useState({bank:'',date:'',amount:'',source:'',prior:''})
  const {t,language}=useLanguage()
  const currency=useCurrency()
  const money=(value:number)=><FormattedMoney value={currency.formatMoney(value)}/>
  useEffect(()=>{getLoans().then(async items=>{const found=items.find(item=>String(item.id)===loanId)??null;setLoan(found);if(found?.loan_type==='PRIVATE_FLEXIBLE')setHistory(await getPrivateLoanHistory(found.id));else if(found)setPayments(await getLoanPayments(found.id))}).finally(()=>setLoading(false))},[loanId])
  const details=loan?.private_details
  const paymentDay=Number(details?.payment_day??loan?.first_payment_date?.slice(-2)??1)
  const remaining=loan ? Number(details?.remaining_installments ?? Math.ceil(Number(loan.outstanding_balance)/Number(loan.monthly_payment||1))) : 0
  const completed=loan ? Math.max(0,Number(loan.term_months)-remaining) : 0
  const totalRepayment=loan ? Number(loan.monthly_payment)*Number(loan.term_months) : 0
  const paidScheduled=loan ? Number(loan.monthly_payment)*completed : 0
  const earlySettlement=loan?projectedEarlySettlement(loan):null
  const schedule=useMemo(()=>{
    if(!loan?.first_payment_date||remaining<=0)return []
    let balance=Number(loan.outstanding_balance)
    const rate=Number(loan.annual_rate)/1200
    return Array.from({length:remaining},(_,index)=>{
      const installmentNumber=completed+index+1
      const interest=Math.round(balance*rate*100)/100
      const amount=Math.min(Number(loan.monthly_payment),balance+interest)
      balance=Math.max(0,balance-(amount-interest))
      return {installmentNumber,date:addMonths(loan.first_payment_date!,installmentNumber-1,paymentDay),amount}
    })
  },[loan,remaining,completed,paymentDay])
  const date=(value:Date|string)=>new Intl.DateTimeFormat(displayLocale(language),{day:'2-digit',month:'short',year:'numeric'}).format(typeof value==='string'?new Date(`${value}T12:00:00`):value)
  const updateStatement=(name:keyof typeof statement,value:string)=>setStatement(current=>({...current,[name]:value}))
  async function openStatement() {
    if (!loan) return
    setStatementStatus('')
    try {
      const accounts=await getBankAccounts()
      setBanks(accounts.filter(account=>account.currency_code==='SAR'))
      setStatement(current=>({...current,amount:String(loan.monthly_payment),bank:String(details?.payment_bank_account_id??loan.destination_bank_account_id??'')}))
      setStatementOpen(true)
    } catch {
      setStatementStatus(t('Unable to load accounts.'))
    }
  }
  async function saveStatement(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!loan || statementBusy) return
    const prior=statement.prior.trim().split(/\r?\n/).filter(Boolean).map(line=>line.trim().match(/^(\d{4}-\d{2}-\d{2})\s*,\s*(\d+(?:\.\d{1,2})?)$/))
    if (prior.some(item=>!item)) {
      setStatementStatus(t('Use YYYY-MM-DD,amount for each prior payment.'))
      return
    }
    setStatementBusy(true)
    setStatementStatus('')
    try {
      await reconcileLoanStatement(loan.id, {payment_bank_account_id:Number(statement.bank),source:statement.source.trim(),
        missing_payment:{payment_date:statement.date,amount:Number(statement.amount)},
        prior_payments:prior.flatMap(item=>item?[{payment_date:item[1],amount:Number(item[2])}]:[])})
      const [loans,updatedPayments]=await Promise.all([getLoans(),getLoanPayments(loan.id)])
      setLoan(loans.find(item=>item.id===loan.id)??loan)
      setPayments(updatedPayments)
      setStatementOpen(false)
      setStatementStatus(t('Loan statement reconciled.'))
    } catch(error) {
      setStatementStatus(error instanceof Error?error.message:t('Unable to reconcile loan statement.'))
    } finally {
      setStatementBusy(false)
    }
  }
  if(loading)return <section className="loan-details-page"><p>{t('Loading loan details…')}</p></section>
  if(!loan)return <section className="loan-details-page"><div className="loan-details-page__empty">{t('Loan not found.')}</div></section>
  if(loan.loan_type==='PRIVATE_FLEXIBLE'){
    const original=Number(details?.principal??loan.principal_amount)
    const agreedExtra=Number(details?.agreed_extra??0)
    const priorPaid=Number(details?.prior_paid??0)
    return <section className="loan-details-page">
      <PageHeader eyebrow={t('Private loan details')} title={loan.name} subtitle={`${loan.lender} · ${t('Private loan — flexible repayment')}`} icon={Landmark}/>
      <div className="loan-details-page__hero">
        <article><span>{t('Outstanding balance')}</span><strong>{money(Number(loan.outstanding_balance))}</strong><small>{t(loan.status==='SETTLED'?'Fully repaid':'Active private obligation')}</small></article>
        <article><span>{t('Original financing')}</span><strong>{money(original)}</strong><small>{t('Recorded principal')}</small></article>
        <article><span>{t('Paid before opening')}</span><strong>{money(priorPaid)}</strong><small>{t('Historical payments')}</small></article>
        <article><span>{t('Status')}</span><strong>{t(loan.status==='SETTLED'?'Settled':'Active')}</strong><small>{t('No fixed end date')}</small></article>
      </div>
      <div className="loan-details-page__layout">
        <section className="loan-details-card"><header><ReceiptText size={17}/><div><h2>{t('Loan agreement')}</h2><p>{t('Read-only financing details')}</p></div></header><dl>
          <div><dt>{t('Original financing')}</dt><dd>{money(original)}</dd></div><div><dt>{t('Agreed additional amount')}</dt><dd>{money(agreedExtra)}</dd></div><div><dt>{t('Total obligation')}</dt><dd>{money(original+agreedExtra)}</dd></div><div><dt>{t('Opening date')}</dt><dd>{details?.record_date?date(details.record_date):'—'}</dd></div><div><dt>{t('Current balance')}</dt><dd>{money(Number(loan.outstanding_balance))}</dd></div><div><dt>{t('Loan End Date')}</dt><dd>{t(loan.status==='SETTLED'?'Completed':'Open-ended')}</dd></div>
        </dl></section>
        <section className="loan-details-card loan-details-schedule"><header><CalendarDays size={17}/><div><h2>{t('Payment history')}</h2><p>{t('Recorded opening balance and repayments')}</p></div></header><div className="loan-details-schedule__head"><span>#</span><span>{t('Date')}</span><span>{t('Amount')}</span><span>{t('Status')}</span></div><div className="loan-details-schedule__rows">{history.map((item,index)=><div key={item.id}><span>{formatDisplayInteger(index+1,language)}</span><span>{date(item.event_date)}</span><strong>{money(Number(item.amount))}</strong><em><CheckCircle2 size={12}/>{t(item.kind==='PAYMENT'?'Paid':'Recorded')}</em></div>)}</div></section>
      </div>
    </section>
  }
  const endDate=loan.first_payment_date?addMonths(loan.first_payment_date,Number(loan.term_months)-1,paymentDay):null
  return <section className="loan-details-page">
    <PageHeader eyebrow={t('Loan details')} title={loan.name} subtitle={`${loan.lender} · ${t(loan.loan_type==='LONG_TERM'?'Long term':loan.loan_type==='SHORT_TERM'?'Short term':'Mortgage')}`} icon={Landmark}/>
    <div className="loan-details-page__hero">
      <article><span>{t('Current Outstanding Balance')}</span><strong>{money(Number(loan.outstanding_balance))}</strong><small>{t('Bank-aligned opening liability')}</small></article>
      <article><span>{t('Remaining Installments')}</span><strong>{formatDisplayInteger(remaining,language)}</strong><small>{money(Number(loan.monthly_payment))} / {t('month')}</small></article>
      <article><span>{t('Loan End Date')}</span><strong>{endDate?date(endDate):'—'}</strong><small>{t('Calculated from the original schedule')}</small></article>
      <article><span>{t('Repayment Progress')}</span><strong>{formatDisplayInteger(completed,language)} / {formatDisplayInteger(Number(loan.term_months),language)}</strong><small>{formatDisplayPercent(Number(loan.term_months)?completed/Number(loan.term_months)*100:0,1,language)}</small></article>
    </div>
    <div className="loan-details-page__layout">
      <section className="loan-details-card">
        <header><ReceiptText size={17}/><div><h2>{t('Financing details')}</h2><p>{t('Original agreement and current position')}</p></div></header>
        <dl>
          <div><dt>{t('Original Principal')}</dt><dd>{money(Number(loan.principal_amount))}</dd></div>
          <div><dt>{t('Net Amount Received')}</dt><dd>{money(Number(loan.amount_received))}</dd></div>
          <div><dt>{t('Upfront Fees')}</dt><dd>{money(Number(loan.fees))}</dd></div>
          <div><dt>{t('Annual Rate')}</dt><dd>{formatDisplayPercent(Number(loan.annual_rate),2,language)}</dd></div>
          <div><dt>{t('Original Term')}</dt><dd>{formatDisplayInteger(Number(loan.term_months),language)} {t('months')}</dd></div>
          <div><dt>{t('First Payment')}</dt><dd>{loan.first_payment_date?date(loan.first_payment_date):'—'}</dd></div>
          <div><dt>{t('Expected Total Repayment')}</dt><dd>{money(totalRepayment)}</dd></div>
          {earlySettlement?<div><dt>{t('Estimated Early Settlement')}</dt><dd>{money(earlySettlement.amount)}</dd></div>:null}
          <div><dt>{t('Scheduled payments completed')}</dt><dd>{money(paidScheduled)}</dd></div>
        </dl>
      </section>
      <section className="loan-details-card loan-details-schedule">
        <header><CalendarDays size={17}/><div><h2>{t('Repayment schedule')}</h2><p>{t('Upcoming installments through the loan end date')}</p></div></header>
        <div className="loan-details-schedule__head"><span>#</span><span>{t('Due Date')}</span><span>{t('Amount')}</span><span>{t('Status')}</span></div>
        <div className="loan-details-schedule__rows">{schedule.map((item,index)=><div key={item.installmentNumber}><span>{formatDisplayInteger(item.installmentNumber,language)}</span><span>{date(item.date)}</span><strong>{money(item.amount)}</strong><em className={index===0?'is-next':''}><CheckCircle2 size={12}/>{t(index===0?'Next':'Upcoming')}</em></div>)}</div>
      </section>
      <section className="loan-details-card loan-details-schedule"><header><ReceiptText size={17}/><div><h2>{t('Payment history')}</h2><p>{t('Recorded monthly installments and their principal and interest split.')}</p></div></header>{payments.length?<><div className="loan-details-schedule__head"><span>#</span><span>{t('Date')}</span><span>{t('Amount')}</span><span>{t('Balance after payment')}</span></div><div className="loan-details-schedule__rows">{payments.map(payment=><div key={payment.id}><span>{formatDisplayInteger(payment.installment_number,language)}</span><span>{date(payment.payment_date)}</span><strong>{money(Number(payment.amount))}<small>{t('Principal')}: {money(Number(payment.principal_paid))} · {t('Interest')}: {money(Number(payment.interest_paid))}</small></strong><em>{money(Number(payment.outstanding_after))}</em></div>)}</div></>:<p className="loan-details-schedule__empty">{t('No monthly payments recorded yet.')}</p>}</section>
      {Boolean(details?.statement_prior_payments?.length)&&<section className="loan-details-card loan-details-schedule">
        <header><ReceiptText size={17}/><div><h2>{t('Paid before opening')}</h2><p>{t('Statement history only')}</p></div></header>
        <div className="loan-details-schedule__rows">{details?.statement_prior_payments?.map(item=><div key={item.date}>
          <span>{date(item.date)}</span><strong>{money(Number(item.amount))}</strong><span>••••{item.bank_last4}</span><em>{t('Recorded')}</em>
        </div>)}</div>
      </section>}
      {details?.opening_balance_date&&loan.status==='ACTIVE'&&<section className="loan-details-card">
        <header><ReceiptText size={17}/><div><h2>{t('Loan statement reconciliation')}</h2></div></header>
        {!statementOpen&&<button type="button" onClick={()=>void openStatement()}>{t('Reconcile loan statement')}</button>}
        {statementOpen&&<form onSubmit={saveStatement} className="loan-statement-form">
          <label>{t('Payment bank account')}<select required value={statement.bank} onChange={event=>updateStatement('bank',event.target.value)}>
            <option value="">{t('Select a bank account')}</option>{banks.map(bank=><option key={bank.id} value={bank.id}>{bank.bank_name} · {bank.account_name} · ••••{bank.account_identifier.slice(-4)}</option>)}
          </select></label>
          <label>{t('Missing payment date')}<DateInput required value={statement.date} onChange={event=>updateStatement('date',event.target.value)}/></label>
          <label>{t('Installment amount')}<input required type="number" step="0.01" min="0.01" value={statement.amount} onChange={event=>updateStatement('amount',event.target.value)}/></label>
          <label>{t('Statement source')}<input required minLength={3} maxLength={120} value={statement.source} onChange={event=>updateStatement('source',event.target.value)}/></label>
          <label>{t('Prior payments for history only')}<textarea rows={5} placeholder="YYYY-MM-DD,amount" value={statement.prior} onChange={event=>updateStatement('prior',event.target.value)}/></label>
          <button type="button" disabled={statementBusy} onClick={()=>setStatementOpen(false)}>{t('Cancel')}</button>
          <button type="submit" disabled={statementBusy}>{t('Apply statement reconciliation')}</button>
        </form>}
        {statementStatus&&<p role="status">{statementStatus}</p>}
      </section>}
    </div>
  </section>
}
