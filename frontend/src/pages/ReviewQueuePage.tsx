import { useEffect, useState } from 'react'
import { ArrowRight, CheckCircle2, FileSpreadsheet, TriangleAlert, EyeOff, Trash2, X } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import PageNavigation from '../components/ui/PageNavigation'
import { useLanguage } from '../context/LanguageContext'
import { deleteImportBatch, getPendingImportBatches, updateImportedOperation, type SavedImportBatch, type SavedImportOperation } from '../services/importReviewService'
import { repairIncompleteMobileMessages, repairSpecificMobileOperations, reparseMobileMessages } from '../services/mobileBridgeService'
import { formatDisplayInteger, formatDisplayNumber } from '../utils/localeFormat'
import { formatDateTime } from '../utils/dateFormat'
import './ReviewQueuePage.css'
import './ReviewQueueActions.css'
import './ReviewQueueMessageCompact.css'

type QueueItem=SavedImportOperation&{filename:string;batchId:number}
const operationsFor=(batch:SavedImportBatch)=>Array.isArray(batch.operations)?batch.operations:[]
const routeFor=(type:string)=>type==='Income'?'/operations/income':type==='Transfer'?'/operations/transfer':type==='Card payment'?'/operations/card-payment':type==='Trade'?'/operations/trade':type==='Expense'?'/operations/expense':type==='Deposit'?'/operations/deposit':type==='Property'?'/operations/property':'/operations'
const newestFirst=(left:SavedImportOperation,right:SavedImportOperation)=>{
  const leftTime=left.transaction_date?Date.parse(left.transaction_date):Number.NaN
  const rightTime=right.transaction_date?Date.parse(right.transaction_date):Number.NaN
  if(Number.isFinite(leftTime)&&Number.isFinite(rightTime)&&leftTime!==rightTime)return rightTime-leftTime
  if(Number.isFinite(rightTime)!==Number.isFinite(leftTime))return Number.isFinite(rightTime)?1:-1
  return right.id-left.id
}
const messageDirection=(value:string):'rtl'|'ltr'=>{
  const arabic=(value.match(/[\u0600-\u06ff]/g)??[]).length
  const latin=(value.match(/[A-Za-z]/g)??[]).length
  return arabic>=latin?'rtl':'ltr'
}
const pendingFor=(batch:SavedImportBatch):QueueItem[]=>operationsFor(batch).filter(item=>item.status==='PENDING').sort(newestFirst).map(item=>({...item,filename:batch.filename??'Phone sync',batchId:batch.id}))
const verificationFor=(item:SavedImportOperation)=>item.amount!==null&&item.transaction_date!==null&&item.operation_type!=='Unclassified'
const confidencePercent=(value:number)=>{
  const numeric=Number(value)
  if(!Number.isFinite(numeric))return 0
  return Math.max(0,Math.min(100,Math.round(numeric<=1?numeric*100:numeric)))
}
const messageParts=(value:string)=>{
  const safeValue=typeof value==='string'&&value.trim()?value:'Message text unavailable'
  const separator=safeValue.indexOf(' · ')
  return separator<0?{sender:'',body:safeValue}:{sender:safeValue.slice(0,separator),body:safeValue.slice(separator+3)}
}

export default function ReviewQueuePage(){
  const{direction,language,t}=useLanguage()
  const navigate=useNavigate()
  const[batches,setBatches]=useState<SavedImportBatch[]>([])
  const[loading,setLoading]=useState(true)
  const[error,setError]=useState('')
  const[deleting,setDeleting]=useState<SavedImportBatch|null>(null)
  const[deleteBusy,setDeleteBusy]=useState(false)
  async function load(){setLoading(true);setError('');try{
    try{await reparseMobileMessages();await repairIncompleteMobileMessages()}catch{ /* The saved queue must remain available if background repair is delayed. */ }
    let next=await getPendingImportBatches()
    if(!Array.isArray(next))throw new Error('Unable to load review queue.')
    const missing=next.flatMap(batch=>operationsFor(batch).filter(item=>item.status==='PENDING'&&item.amount===null).map(item=>item.id))
    if(missing.length){try{await repairSpecificMobileOperations(missing);const refreshed=await getPendingImportBatches();if(Array.isArray(refreshed))next=refreshed}catch{ /* Show the saved rows and allow a later refresh. */ }}
    setBatches(next)
  }catch(reason){setError(t(reason instanceof Error?reason.message:'Unable to load review queue.'))}finally{setLoading(false)}}
  useEffect(()=>{void load()},[])
  const items:QueueItem[]=batches.flatMap(pendingFor).sort(newestFirst)
  async function ignore(item:QueueItem){await updateImportedOperation(item.id,'IGNORED');setBatches(current=>current.map(batch=>({...batch,operations:operationsFor(batch).map(operation=>operation.id===item.id?{...operation,status:'IGNORED'}:operation)})).filter(batch=>operationsFor(batch).some(operation=>operation.status==='PENDING')))}
  async function removeDocument(){if(!deleting)return;setDeleteBusy(true);setError('');try{await deleteImportBatch(deleting.id);setBatches(current=>current.filter(batch=>batch.id!==deleting.id));setDeleting(null)}catch(reason){setError(t(reason instanceof Error?reason.message:'The document could not be deleted.'));setDeleting(null)}finally{setDeleteBusy(false)}}
  return <section className="review-queue">
    <header><div><p>{t('Accounting workspace')}</p><h1>{t('Review Queue')}</h1><span>{t('Review phone-synced operations before they are posted to the General Ledger.')}</span></div><PageNavigation/></header>
    <div className="review-queue__stats"><article><span>{t('Pending review')}</span><strong>{formatDisplayInteger(items.length,language)}</strong><small>{t('Across')} {formatDisplayInteger(batches.length,language)} {t('files')}</small></article><article><span>{t('Fields detected')}</span><strong>{formatDisplayInteger(items.filter(item=>item.amount!==null&&item.transaction_date!==null&&item.operation_type!=='Unclassified').length,language)}</strong><small>{t('Signals found, not measured accuracy')}</small></article><article><span>{t('Reminders due')}</span><strong>{formatDisplayInteger(batches.filter(batch=>batch.reminder_due).length,language)}</strong><small>{t('Every 3 days')}</small></article></div>
    <section className="review-queue__panel"><div className="review-queue__head"><div><h2>{t('Phone-synced operations')}</h2><p>{t('Drafts only — nothing below has been posted.')}</p></div><button type="button" onClick={()=>void load()}>{t('Refresh')}</button></div>
      {loading?<p>{t('Loading review queue…')}</p>:error?<p className="review-queue__error">{error}</p>:!items.length?<div className="review-queue__empty"><CheckCircle2 size={22}/><strong>{t('No pending operations')}</strong><span>{t('Your review queue is clear.')}</span></div>:<div className="review-queue__timeline">
        <details className="review-queue__file-manager"><summary><FileSpreadsheet size={14}/>{t('Manage imported files')}<small>{formatDisplayInteger(batches.length,language)}</small></summary><div>{batches.map(batch=>{const pendingCount=operationsFor(batch).filter(item=>item.status==='PENDING').length;if(!pendingCount)return null;return <article key={batch.id}><span><strong>{batch.filename??t('Phone sync')}</strong><small>{formatDisplayInteger(pendingCount,language)} {t('awaiting review')}</small></span><button type="button" onClick={()=>setDeleting(batch)}><Trash2 size={13}/>{t('Delete File')}</button></article>})}</div></details>
        <div className="review-queue__table-wrap"><table className="review-queue__table"><thead><tr><th>{t('Sequence')}</th><th>{t('Type')}</th><th>{t('Message text')}</th><th>{t('Date & Time')}</th><th>{t('Amount')}</th><th>{t('Verification')}</th><th>{t('Actions')}</th></tr></thead><tbody>{items.map(item=>{const{sender,body}=messageParts(item.description);const messageDir=messageDirection(body);const verified=verificationFor(item);return <tr key={item.id}><td data-label={t('Sequence')}><span className="review-queue__reference">{item.operation_reference??`OP-${item.id}`}</span></td><td data-label={t('Type')}><strong className="review-queue__type">{t(item.operation_type??'Unclassified')}</strong></td><td data-label={t('Message text')}><div className="review-queue__sms">{sender?<span className="review-queue__sender" dir="ltr">{sender}</span>:null}<small className="review-queue__message" dir={messageDir}>{body}</small></div></td><td data-label={t('Date & Time')}><time>{item.transaction_date?formatDateTime(item.transaction_date):t('Date Not Found')}</time></td><td data-label={t('Amount')}><strong className="review-queue__amount">{item.amount===null?t('Amount not found'):`${item.currency??''} ${formatDisplayNumber(item.amount,undefined,language)}`.trim()}</strong></td><td data-label={t('Verification')}><span className={`review-queue__verification ${verified?'is-complete':'is-review'}`}>{verified?<CheckCircle2 size={13}/>:<TriangleAlert size={13}/>}<strong>{t(verified?'Complete':'Needs review')}</strong><small>{t('Extraction confidence')} {formatDisplayInteger(confidencePercent(item.confidence),language)}%</small></span></td><td data-label={t('Actions')}><span className="review-queue__actions"><button className="is-ignore" type="button" onClick={()=>void ignore(item)}><EyeOff size={13}/>{t('Ignore')}</button><button type="button" onClick={()=>navigate(routeFor(item.operation_type),{state:{importedOperation:item}})}>{t('Review')} <ArrowRight size={14} style={direction==='rtl'?{transform:'rotate(180deg)'}:undefined}/></button></span></td></tr>})}</tbody></table></div>
      </div>}
    </section>
    {deleting&&<div className="review-delete-modal" role="dialog" aria-modal="true" aria-labelledby="queue-delete-title" onMouseDown={event=>{if(event.currentTarget===event.target&&!deleteBusy)setDeleting(null)}}><section><header><span><Trash2 size={18}/></span><div><h2 id="queue-delete-title">{t('Delete Imported File?')}</h2><p>{deleting.filename??t('Phone sync')}</p></div><button type="button" aria-label={t('Close')} disabled={deleteBusy} onClick={()=>setDeleting(null)}><X size={16}/></button></header><div><strong>{t('All unposted operations from this file will leave the queue.')}</strong><p>{t('Previously posted accounting records and duplicate-protection fingerprints remain preserved.')}</p></div><footer><button type="button" disabled={deleteBusy} onClick={()=>setDeleting(null)}>{t('Keep File')}</button><button type="button" disabled={deleteBusy} onClick={()=>void removeDocument()}>{t(deleteBusy?'Deleting…':'Delete File')}</button></footer></section></div>}
  </section>
}
