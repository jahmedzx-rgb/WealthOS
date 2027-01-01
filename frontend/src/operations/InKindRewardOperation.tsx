import { useEffect, useMemo, useState, type FormEvent } from 'react'

import AmountInput from '../components/AmountInput'
import MarketSecurityLookup from '../components/MarketSecurityLookup'
import { useLanguage } from '../context/LanguageContext'
import { usePortfolios } from '../hooks/usePortfolios'
import { useSecurities } from '../hooks/useSecurities'
import { recordInKindReward } from '../services/portfolioService'
import { toLocalDateTime, useImportedOperationDraft } from '../hooks/useImportedOperationDraft'
import OperationForm from './OperationForm'
import './OpeningPortfolioOperation.css'

type RewardRow={symbol:string;securityId:string;quantity:string;unitCost:string;allocatedCost:string}
const ABYAN_POINTS_ROWS:RewardRow[]=[
  {symbol:'AAPL',securityId:'',quantity:'0.004921',unitCost:'338.47',allocatedCost:'1.6666667'},
  {symbol:'AMD',securityId:'',quantity:'0.003465',unitCost:'491.57',allocatedCost:'1.6666667'},
  {symbol:'NVDA',securityId:'',quantity:'0.008073',unitCost:'207.18',allocatedCost:'1.6666667'},
  {symbol:'TSLA',securityId:'',quantity:'0.004075',unitCost:'411.55',allocatedCost:'1.6666667'},
]

export default function InKindRewardOperation(){
  const{t}=useLanguage();const imported=useImportedOperationDraft();const{portfolios}=usePortfolios();const{securities,refresh}=useSecurities()
  const reportedAmount=imported.draft?.currency==='SAR'?Number(imported.draft.amount):0
  const rewardAmount=reportedAmount>0?reportedAmount:25
  const[portfolioId,setPortfolioId]=useState('');const[rows,setRows]=useState<RewardRow[]>(()=>ABYAN_POINTS_ROWS.map(row=>({
    ...row,allocatedCost:(rewardAmount/3.75/ABYAN_POINTS_ROWS.length).toFixed(7),
  })));const[transactionDate,setTransactionDate]=useState('');const[message,setMessage]=useState('');const[saving,setSaving]=useState(false)
  const portfolio=portfolios.find(item=>String(item.id)===portfolioId)
  const total=useMemo(()=>rows.reduce((sum,row)=>sum+Number(row.allocatedCost||0),0),[rows])
  const valid=Boolean(portfolioId&&transactionDate&&rows.every(row=>row.securityId&&Number(row.quantity)>0&&Number(row.unitCost)>0&&Number(row.allocatedCost)>0))

  useEffect(()=>{if(!imported.draft)return;setTransactionDate(toLocalDateTime(imported.draft.transaction_date))},[imported.draft])
  useEffect(()=>{if(portfolioId||!portfolios.length)return;const selected=portfolios.find(item=>item.base_currency_code==='USD'&&/abyan/i.test(`${item.broker_name??''} ${item.name}`));if(selected)setPortfolioId(String(selected.id))},[portfolioId,portfolios])
  useEffect(()=>{if(!securities.length)return;setRows(current=>current.map(row=>{if(row.securityId)return row;const security=securities.find(item=>[item.symbol,item.market_symbol].some(value=>value?.toUpperCase()===row.symbol));return security?{...row,securityId:String(security.id)}:row}))},[securities])
  function change(index:number,key:'securityId'|'quantity'|'unitCost'|'allocatedCost',value:string){setRows(current=>current.map((row,rowIndex)=>rowIndex===index?{...row,[key]:value}:row))}
  async function submit(event:FormEvent){event.preventDefault();if(!valid||saving)return;setSaving(true);setMessage('');try{const source=(imported.draft?.operation_reference??`sms-${imported.draft?.id??Date.now()}`).replace(/^OP-/i,'op-').replace(/[^A-Za-z0-9._-]/g,'-');const result=await recordInKindReward(Number(portfolioId),{transaction_date:new Date(transactionDate).toISOString(),source_key:source,description:'Abyan Points · In-kind stock reward',source_amount:rewardAmount,source_currency_code:'SAR',items:rows.map(row=>({security_id:Number(row.securityId),quantity:Number(row.quantity),unit_cost:Number(row.unitCost),allocated_cost:Number(row.allocatedCost)}))});await imported.confirm(result.related_reference,'PORTFOLIO',Number(portfolioId));setMessage(t('In-kind investment reward recorded successfully.'))}catch(error){setMessage(error instanceof Error?error.message:t('Unable to record the investment reward.'))}finally{setSaving(false)}}
  return <OperationForm className="opening-portfolio" title={t('In-kind Investment Reward')} onSubmit={submit} preview={<div className="income-operation__effects"><h4>{t('Accounting impact')}</h4><p><span>{t('Reward value')}</span><strong>SAR {rewardAmount.toFixed(2)} · USD {total.toFixed(2)}</strong></p><p><span>{t('Brokerage cash')}</span><strong>{t('No cash movement')}</strong></p><p><span>{t('Rewarded securities')}</span><strong>{rows.length}</strong></p></div>}>
    <div className="opening-portfolio__top"><label>{t('Portfolio')}<select value={portfolioId} onChange={event=>setPortfolioId(event.target.value)} required><option value="">{t('Select Portfolio')}</option>{portfolios.filter(item=>item.base_currency_code==='USD').map(item=><option value={item.id} key={item.id}>{item.broker_name} · {item.name}</option>)}</select></label><label>{t('Reward date')}<input type="datetime-local" value={transactionDate} onChange={event=>setTransactionDate(event.target.value)}/></label></div>
    <div className="opening-portfolio__positions"><header><div><strong>{t('Rewarded Securities')}</strong><small>{t('Quantity and acquisition price are taken from the broker statement.')}</small></div></header>{rows.map((row,index)=><section key={row.symbol}><div className="opening-portfolio__security"><span>{String(index+1).padStart(2,'0')}</span><MarketSecurityLookup value={row.securityId} securities={securities} allowedCurrency={portfolio?.base_currency_code} onChange={value=>change(index,'securityId',value)} onRegistered={refresh}/></div><label>{t('Quantity')}<AmountInput value={row.quantity} min="0.000001" decimalPlaces={6} onChange={event=>change(index,'quantity',event.target.value)}/></label><label>{t('Market price')}<AmountInput value={row.unitCost} min="0.000001" decimalPlaces={6} onChange={event=>change(index,'unitCost',event.target.value)}/></label><label>{t('Allocated reward value')}<AmountInput value={row.allocatedCost} min="0.000001" decimalPlaces={7} onChange={event=>change(index,'allocatedCost',event.target.value)}/></label><strong>{row.symbol}</strong></section>)}</div>
    <p className="opening-portfolio__note">{t('This reward increases investment holdings and income without reducing brokerage cash.')}</p>{message&&<p className={message.includes('successfully')?'opening-portfolio__success':'opening-portfolio__error'}>{message}</p>}<button type="submit" disabled={!valid||saving}>{t(saving?'Saving...':'Record Investment Reward')}</button>
  </OperationForm>
}
