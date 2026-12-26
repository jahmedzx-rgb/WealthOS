import DateInput from '../components/DateInput'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'

import OperationForm from './OperationForm'
import { transfer } from '../services/transferService'
import { usePostingAccounts } from '../hooks/usePostingAccounts'
import { postingReference, toLocalDateTime, useImportedOperationDraft } from '../hooks/useImportedOperationDraft'
import { getBankAccounts, type BankAccount } from '../services/accountingService'
import { useLanguage } from '../context/LanguageContext'
import { getFinancialPlatforms, type FinancialPlatform } from '../services/financialPlatformService'
import { usePortfolios } from '../hooks/usePortfolios'

const normalizeDigits=(value:string)=>value.replace(/[٠-٩]/g,digit=>String('٠١٢٣٤٥٦٧٨٩'.indexOf(digit))).replace(/[۰-۹]/g,digit=>String('۰۱۲۳۴۵۶۷۸۹'.indexOf(digit)))
const accountLast4=(value:string)=>normalizeDigits(value).replace(/\D/g,'').slice(-4)
const bankAccountLabel=(account:BankAccount,language:string)=>`${account.bank_name} · ${account.account_name} · ••••${accountLast4(account.account_identifier)} · ${account.currency_code} ${Number(account.current_balance).toLocaleString(language==='ar'?'ar-SA':'en-US',{minimumFractionDigits:2})}`
const transferSuffixes=(value:string)=>{
  const text=normalizeDigits(value)
  const source=text.match(/(?:^|\s)(?:من|from)\s*(?:حساب\s*)?[*xX•·\s]*([0-9]{4})\*?/i)?.[1]??null
  const explicitDestination=text.match(/(?:^|\s)(?:إلى|الى|لـ?|to)\s*(?:حساب\s*)?[*xX•·\s]*([0-9]{4})\*?/i)?.[1]??null
  // Al Rajhi inbound messages can put the receiving account immediately
  // before "من/from" without an إلى/to marker: "... SR 44 1168 من 7304".
  // In that layout the first suffix is the destination and the suffix after
  // من/from is the source account.
  const implicitInboundDestination=/(?:حوالة|تحويل|transfer).{0,50}(?:واردة|وارد|incoming)/i.test(text)
    ?text.match(/(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال)\s*\d[\d,.]*\s*[*xX•·\s]*([0-9]{4})\s*(?:من|from)\b/i)?.[1]
      ??text.match(/\d[\d,.]*\s*(?:SAR|SR(?![A-Za-z])|ر\.?س|ريال)\s*[*xX•·\s]*([0-9]{4})\s*(?:من|from)\b/i)?.[1]
      ??null
    :null
  const destination=explicitDestination??implicitInboundDestination
  return{source,destination}
}

export default function TransferOperation() {
  const {t,language}=useLanguage()
  const imported=useImportedOperationDraft()
  const {accounts,loading,error}=usePostingAccounts()
  const {portfolios,loading:portfoliosLoading,error:portfoliosError}=usePortfolios()
  const cashAccounts=accounts.filter(account=>account.is_cash_account)
  const [fromAccountCode, setFromAccountCode] =
    useState('')
  const [toAccountCode, setToAccountCode] =
    useState('')
  const [bankAccounts,setBankAccounts]=useState<BankAccount[]>([])
  const [fromBankAccountId,setFromBankAccountId]=useState('')
  const [closedSourceLast4,setClosedSourceLast4]=useState('')
  const [closedDestinationLast4,setClosedDestinationLast4]=useState('')
  const [statementReference,setStatementReference]=useState('')
  const [toBankAccountId,setToBankAccountId]=useState('')
  const [platforms,setPlatforms]=useState<FinancialPlatform[]>([])
  const [fromBrokerageTarget,setFromBrokerageTarget]=useState('')
  const [toBrokerageTarget,setToBrokerageTarget]=useState('')
  const [amount, setAmount] = useState(imported.draft?.amount==null?'':String(Math.abs(imported.draft.amount)))
  const [transactionDate, setTransactionDate] =
    useState(toLocalDateTime(imported.draft?.transaction_date))
  const [description, setDescription] =
    useState(imported.draft?.description||t('Funds transfer'))

  const [message, setMessage] = useState('')
  const [submitting,setSubmitting]=useState(false)
  const submittingRef=useRef(false)
  const prefillApplied=useRef(false)
  const fromClosedAccount = fromAccountCode === 'closed-account'
  const toClosedAccount = toAccountCode === 'closed-account'
  const needsStatementReference = (fromClosedAccount || toClosedAccount) && !imported.draft
  const invalidClosedAccount = (fromClosedAccount && !/^[0-9]{4}$/.test(closedSourceLast4))
    || (toClosedAccount && !/^[0-9]{4}$/.test(closedDestinationLast4))
    || (needsStatementReference && !/^[A-Za-z0-9][A-Za-z0-9-]{2,63}$/.test(statementReference.trim()))
  useEffect(()=>{getBankAccounts().then(setBankAccounts).catch(()=>setBankAccounts([]));getFinancialPlatforms().then(setPlatforms).catch(()=>setPlatforms([]))},[])
  useEffect(()=>{
    if(prefillApplied.current||!bankAccounts.length||!imported.draft?.description)return
    const suffixes=transferSuffixes(imported.draft.description)
    const source=suffixes.source?bankAccounts.find(account=>accountLast4(account.account_identifier)===suffixes.source):null
    const destination=suffixes.destination?bankAccounts.find(account=>accountLast4(account.account_identifier)===suffixes.destination):null
    if(source){setFromAccountCode('1120');setFromBankAccountId(String(source.id))}
    if(destination){setToAccountCode('1120');setToBankAccountId(String(destination.id))}
    prefillApplied.current=true
  },[bankAccounts,imported.draft?.description])
  useEffect(()=>{
    if(!imported.draft?.description||!portfolios.length||toBrokerageTarget)return
    const normalized=normalizeDigits(imported.draft.description).toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'')
    const matched=portfolios.find(portfolio=>[portfolio.broker_name,portfolio.name].filter(Boolean).some(value=>normalized.includes(String(value).toLowerCase().replace(/[^\p{L}\p{N}]+/gu,''))))
    if(matched&&/(?:الحساب\s+الاستثماري|investment)/i.test(imported.draft.description)){
      setToAccountCode('1130')
      setToBrokerageTarget(`portfolio:${matched.id}`)
    }
  },[imported.draft?.description,portfolios,toBrokerageTarget])

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault()

    if(submittingRef.current)return
    submittingRef.current=true
    setSubmitting(true)

    try {
      const result=await transfer({
        from_account_code: fromClosedAccount ? 3150 : Number(fromAccountCode),
        closed_source_last4: fromClosedAccount ? closedSourceLast4 : undefined,
        to_account_code: toClosedAccount ? 3150 : Number(toAccountCode),
        closed_destination_last4: toClosedAccount ? closedDestinationLast4 : undefined,
        statement_reference: needsStatementReference ? statementReference.trim() : undefined,
        from_bank_account_id: fromAccountCode==='1120'?Number(fromBankAccountId):undefined,
        to_bank_account_id: toAccountCode==='1120'?Number(toBankAccountId):undefined,
        from_investment_platform_id: fromAccountCode==='1130'&&fromBrokerageTarget.startsWith('platform:')?Number(fromBrokerageTarget.split(':')[1]):undefined,
        to_investment_platform_id: toAccountCode==='1130'&&toBrokerageTarget.startsWith('platform:')?Number(toBrokerageTarget.split(':')[1]):undefined,
        from_portfolio_id: fromAccountCode==='1130'&&fromBrokerageTarget.startsWith('portfolio:')?Number(fromBrokerageTarget.split(':')[1]):undefined,
        to_portfolio_id: toAccountCode==='1130'&&toBrokerageTarget.startsWith('portfolio:')?Number(toBrokerageTarget.split(':')[1]):undefined,
        imported_operation_id: imported.draft?.id,
        amount: Number(amount),
        transaction_date: transactionDate,
        description,
      })

      await imported.confirm(postingReference(result,'transfer'))

      setMessage(t('Transfer completed successfully.'))
    } catch {
      setMessage(t('Unable to complete the transfer.'))
    } finally {
      submittingRef.current=false
      setSubmitting(false)
    }
  }

  return (
    <OperationForm
      title={t('Transfer Funds')}
      onSubmit={handleSubmit}
    >
      <div>
        <label>{t('From Account')}</label>

        <select
          value={fromAccountCode}
          onChange={(event) => {
            setFromAccountCode(event.target.value)
            if (event.target.value === 'closed-account') setToAccountCode('1120')
          }}
        >
          <option value="">{t('Select Source Account')}</option>
          {cashAccounts.filter(account=>!toClosedAccount||account.code===1120).map(account=><option value={account.code} key={account.code}>{account.name}</option>)}
          <option value="closed-account">{t('From a closed account')}</option>
        </select>
      </div>

      {fromClosedAccount&&<div>
        <label htmlFor="closed-source-last4">{t('Last four digits of closed account')}</label>
        <input id="closed-source-last4" type="text" inputMode="numeric" required pattern="[0-9]{4}"
          value={closedSourceLast4} onChange={event=>setClosedSourceLast4(normalizeDigits(event.target.value).replace(/\D/g,'').slice(0,4))} />
      </div>}

      {fromAccountCode==='1120'&&<div><label>{t('Source Bank Account')}</label><select value={fromBankAccountId} onChange={event=>setFromBankAccountId(event.target.value)}><option value="">{t('Select Source Bank Account')}</option>{bankAccounts.map(account=><option value={account.id} key={account.id}>{bankAccountLabel(account,language)}</option>)}</select></div>}

      {fromAccountCode==='1130'&&<div><label>{t('Source Brokerage Account')}</label><select value={fromBrokerageTarget} onChange={event=>setFromBrokerageTarget(event.target.value)}><option value="">{t('Select Source Brokerage Account')}</option><optgroup label={t('Brokerage portfolios')}>{portfolios.map(portfolio=><option value={`portfolio:${portfolio.id}`} key={`portfolio:${portfolio.id}`}>{portfolio.broker_name?`${portfolio.broker_name} · `:''}{portfolio.name} · {portfolio.base_currency_code} {Number(portfolio.cash_balance??0).toLocaleString(language==='ar'?'ar-SA':'en-US',{minimumFractionDigits:2})}</option>)}</optgroup><optgroup label={t('Investment platforms')}>{platforms.filter(platform=>platform.id).map(platform=><option value={`platform:${platform.id}`} key={`platform:${platform.id}`}>{language==='ar'?platform.name_ar:platform.name} · {platform.currency_code??'SAR'} {Number(platform.cash_balance??0).toLocaleString(language==='ar'?'ar-SA':'en-US',{minimumFractionDigits:2})}</option>)}</optgroup></select></div>}

      <div>
        <label>{t('To Account')}</label>

        <select
          value={toAccountCode}
          onChange={(event) => {
            setToAccountCode(event.target.value)
            if (event.target.value === 'closed-account') setFromAccountCode('1120')
          }}
        >
          <option value="">{t('Select Destination Account')}</option>
          {cashAccounts.filter(account=>account.code===1120||(!fromClosedAccount&&String(account.code)!==fromAccountCode)).map(account=><option value={account.code} key={account.code}>{account.name}</option>)}
          {!fromClosedAccount&&<option value="closed-account">{t('To a closed account')}</option>}
        </select>
      </div>

      {toClosedAccount&&<div>
        <label htmlFor="closed-destination-last4">{t('Last four digits of closed account')}</label>
        <input id="closed-destination-last4" type="text" inputMode="numeric" required pattern="[0-9]{4}"
          value={closedDestinationLast4} onChange={event=>setClosedDestinationLast4(normalizeDigits(event.target.value).replace(/\D/g,'').slice(0,4))} />
      </div>}

      {toAccountCode==='1120'&&<div><label>{t('Destination Bank Account')}</label><select value={toBankAccountId} onChange={event=>setToBankAccountId(event.target.value)}><option value="">{t('Select Destination Bank Account')}</option>{bankAccounts.filter(account=>String(account.id)!==fromBankAccountId).map(account=><option value={account.id} key={account.id}>{bankAccountLabel(account,language)}</option>)}</select></div>}

      {toAccountCode==='1130'&&<div><label>{t('Destination Brokerage Account')}</label><select value={toBrokerageTarget} onChange={event=>setToBrokerageTarget(event.target.value)}><option value="">{t('Select Destination Brokerage Account')}</option><optgroup label={t('Brokerage portfolios')}>{portfolios.filter(portfolio=>`portfolio:${portfolio.id}`!==fromBrokerageTarget).map(portfolio=><option value={`portfolio:${portfolio.id}`} key={`portfolio:${portfolio.id}`}>{portfolio.broker_name?`${portfolio.broker_name} · `:''}{portfolio.name} · {portfolio.base_currency_code} {Number(portfolio.cash_balance??0).toLocaleString(language==='ar'?'ar-SA':'en-US',{minimumFractionDigits:2})}</option>)}</optgroup><optgroup label={t('Investment platforms')}>{platforms.filter(platform=>platform.id&&`platform:${platform.id}`!==fromBrokerageTarget).map(platform=><option value={`platform:${platform.id}`} key={`platform:${platform.id}`}>{language==='ar'?platform.name_ar:platform.name} · {platform.currency_code??'SAR'} {Number(platform.cash_balance??0).toLocaleString(language==='ar'?'ar-SA':'en-US',{minimumFractionDigits:2})}</option>)}</optgroup></select></div>}

      <div>
        <label>{t('Amount')}</label>

        <input
          type="number"
          step={fromClosedAccount || toClosedAccount ? '0.01' : undefined}
          value={amount}
          onChange={(event) =>
            setAmount(event.target.value)
          }
        />
      </div>

      <div>
        <label>{t('Transaction Date')}</label>

        <DateInput
          type="datetime-local"
          value={transactionDate}
          onChange={(event) =>
            setTransactionDate(event.target.value)
          }
        />
      </div>

      <div>
        <label>{t('Description')}</label>

        <input
          type="text"
          value={description}
          onChange={(event) =>
            setDescription(event.target.value)
          }
        />
      </div>

      {needsStatementReference&&<div>
        <label htmlFor="closed-transfer-reference">{t('Bank statement reference')}</label>
        <input id="closed-transfer-reference" type="text" required maxLength={64}
          value={statementReference} onChange={event=>setStatementReference(event.target.value)} />
      </div>}

      {(error||portfoliosError)&&<p>{error||portfoliosError}</p>}
      <button type="submit" disabled={submitting||loading||portfoliosLoading||!fromAccountCode||!toAccountCode||!amount||!transactionDate||invalidClosedAccount||(fromAccountCode==='1120'&&!fromBankAccountId)||(toAccountCode==='1120'&&!toBankAccountId)||(fromAccountCode==='1130'&&!fromBrokerageTarget)||(toAccountCode==='1130'&&!toBrokerageTarget)}>
        {t('Transfer')}
      </button>

      {message && <p>{message}</p>}
    </OperationForm>
  )
}
