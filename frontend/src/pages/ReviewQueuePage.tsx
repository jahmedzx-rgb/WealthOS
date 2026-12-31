import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, ArrowRight, CheckCircle2, ChevronDown, ChevronsLeft, ChevronsRight, FileSpreadsheet, TriangleAlert, EyeOff, Trash2, X } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import PageNavigation from '../components/ui/PageNavigation'
import PostedQueueReconciliation from '../components/PostedQueueReconciliation'
import { useLanguage } from '../context/LanguageContext'
import { deleteImportBatch, getPendingReviewPage, reclassifyPendingTransfers, updateImportedOperation, updateImportedOperationType, type PendingReviewBatch, type PendingReviewFilters, type PendingReviewItem, type PendingReviewPage } from '../services/importReviewService'
import { repairSpecificMobileOperations } from '../services/mobileBridgeService'
import { formatDisplayInteger, formatDisplayNumber } from '../utils/localeFormat'
import { formatDateTime } from '../utils/dateFormat'
import { optionPremiumFromTradeText } from '../utils/optionContract'
import './ReviewQueuePage.css'
import './ReviewQueueActions.css'
import './ReviewQueueMessageCompact.css'

const PAGE_SIZE=50
const OPERATION_TYPES=['Income','Expense','Transfer','Card payment','Trade','Deposit','Property','Unclassified'] as const
const emptyPage:PendingReviewPage={items:[],batches:[],page:1,page_size:PAGE_SIZE,pages:1,total:0,fields_detected:0,reminders_due:0}
const routeFor=(type:string,description='')=>type==='Trade'&&/Abyan Points|points conversion/i.test(description)?'/operations/in-kind-reward':type==='Income'?'/operations/income':type==='Transfer'?'/operations/transfer':type==='Card payment'?'/operations/card-payment':type==='Trade'?'/operations/trade':type==='Expense'?'/operations/expense':type==='Deposit'?'/operations/deposit':type==='Property'?'/operations/property':'/operations'
const displayOperationReference=(reference:string|null|undefined,id:number)=>(reference??String(id).padStart(9,'0')).replace(/^OP-/i,'')
const messageDirection=(value:string):'rtl'|'ltr'=>{
  const arabic=(value.match(/[\u0600-\u06ff]/g)??[]).length
  const latin=(value.match(/[A-Za-z]/g)??[]).length
  return arabic>=latin?'rtl':'ltr'
}
const verificationFor=(item:PendingReviewItem)=>{
  const amount=Number(item.amount)
  return Number.isFinite(amount)&&amount>0&&Boolean(item.currency?.trim())&&
    Boolean(item.transaction_date)&&Boolean(item.operation_type)&&item.operation_type!=='Unclassified'
}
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
const displayedAmount=(item:PendingReviewItem)=>{
  if(item.operation_type!=='Trade')return item.amount
  const premium=optionPremiumFromTradeText(`${item.description} ${item.source_text}`)
  if(premium===null)return item.amount
  const rawUnitAmount=Number(item.amount)
  return item.amount===null||Math.abs(rawUnitAmount-premium/100)<0.005?premium:item.amount
}
const FilterHeader=({label,active,children}:{label:string;active:boolean;children:ReactNode})=><details className={`review-queue__column-filter${active?' is-active':''}`}><summary>{label}<ChevronDown size={12}/></summary><div className="review-queue__filter-menu" onClick={event=>event.stopPropagation()}>{children}</div></details>

export default function ReviewQueuePage(){
  const{direction,language,t}=useLanguage()
  const navigate=useNavigate()
  const[data,setData]=useState<PendingReviewPage>(emptyPage)
  const[page,setPage]=useState(1)
  const[filters,setFilters]=useState<PendingReviewFilters>({})
  const[loading,setLoading]=useState(true)
  const[error,setError]=useState('')
  const[deleting,setDeleting]=useState<PendingReviewBatch|null>(null)
  const[deleteBusy,setDeleteBusy]=useState(false)
  const[typeSaving,setTypeSaving]=useState<Set<number>>(new Set())
  const classificationApplied=useRef(false)
  const repairAttempted=useRef(new Set<number>())
  const load=useCallback(async(targetPage:number)=>{setLoading(true);setError('');try{if(!classificationApplied.current){try{await reclassifyPendingTransfers();classificationApplied.current=true}catch{/* Keep the queue usable and retry on the next load. */}}let next=await getPendingReviewPage(targetPage,PAGE_SIZE,filters);const repairIds=next.items.filter(item=>(item.amount===null||!item.currency||/AlRajhiBank/i.test(item.description))&&!repairAttempted.current.has(item.id)).map(item=>item.id);if(repairIds.length){repairIds.forEach(id=>repairAttempted.current.add(id));try{const repaired=await repairSpecificMobileOperations(repairIds);if(repaired.refreshed>0)next=await getPendingReviewPage(targetPage,PAGE_SIZE,filters)}catch{/* A repair failure must not block review of the page. */}}setData(next);if(next.page!==targetPage)setPage(next.page)}catch(reason){setError(t(reason instanceof Error?reason.message:'Unable to load review queue.'))}finally{setLoading(false)}},[filters,t])
  useEffect(()=>{const timer=window.setTimeout(()=>void load(page),250);return()=>window.clearTimeout(timer)},[load,page])
  const setFilter=<K extends keyof PendingReviewFilters>(key:K,value:PendingReviewFilters[K])=>{setPage(1);setFilters(current=>({...current,[key]:value||undefined}))}
  const hasFilters=Object.values(filters).some(Boolean)
  async function ignore(item:PendingReviewItem){await updateImportedOperation(item.id,'IGNORED');await load(page)}
  async function changeOperationType(item:PendingReviewItem,operationType:string){
    if(operationType===item.operation_type)return
    setTypeSaving(current=>new Set(current).add(item.id));setError('')
    try{const updated=await updateImportedOperationType(item.id,operationType);setData(current=>({...current,items:current.items.map(row=>row.id===item.id?{...row,...updated}:row)}))}
    catch(reason){setError(t(reason instanceof Error?reason.message:'The operation type could not be updated.'))}
    finally{setTypeSaving(current=>{const next=new Set(current);next.delete(item.id);return next})}
  }
  async function removeDocument(){if(!deleting)return;setDeleteBusy(true);setError('');try{await deleteImportBatch(deleting.id);setDeleting(null);setPage(1);await load(1)}catch(reason){setError(t(reason instanceof Error?reason.message:'The document could not be deleted.'));setDeleting(null)}finally{setDeleteBusy(false)}}
  const pagination=(position:'top'|'bottom')=><nav className={`review-queue__pagination is-${position}`} aria-label={`${t('Review Queue')} — ${t(position==='top'?'Top navigation':'Bottom navigation')}`}><span className="review-queue__pagination-actions is-start"><button type="button" disabled={data.page<=1} onClick={()=>setPage(1)}><ChevronsLeft size={14}/>{t('First')}</button><button type="button" disabled={data.page<=1} onClick={()=>setPage(current=>Math.max(1,current-1))}><ArrowLeft size={14}/>{t('Previous')}</button></span><span className="review-queue__pagination-status">{formatDisplayInteger(data.page,language)} / {formatDisplayInteger(data.pages,language)}<small>{formatDisplayInteger(data.page_size,language)} {t('operations per page')}</small></span><span className="review-queue__pagination-actions is-end"><button type="button" disabled={data.page>=data.pages} onClick={()=>setPage(current=>Math.min(data.pages,current+1))}>{t('Next')}<ArrowRight size={14}/></button><button type="button" disabled={data.page>=data.pages} onClick={()=>setPage(data.pages)}>{t('Last')}<ChevronsRight size={14}/></button></span></nav>
  return <section className="review-queue">
    <header><div><p>{t('Accounting workspace')}</p><h1>{t('Review Queue')}</h1><span>{t('Review phone-synced operations before they are posted to the General Ledger.')}</span></div><PageNavigation/></header>
    <div className="review-queue__stats"><article><span>{t('Pending review')}</span><strong>{formatDisplayInteger(data.total,language)}</strong><small>{t('Across')} {formatDisplayInteger(data.batches.length,language)} {t('files')}</small></article><article><span>{t('Fields detected')}</span><strong>{formatDisplayInteger(data.fields_detected,language)}</strong><small>{t('Signals found, not measured accuracy')}</small></article><article><span>{t('Reminders due')}</span><strong>{formatDisplayInteger(data.reminders_due,language)}</strong><small>{t('Every 3 days')}</small></article></div>
    <PostedQueueReconciliation onLinked={() => void load(page)}/>
    <section className="review-queue__panel"><div className="review-queue__head"><div><h2>{t('Phone-synced operations')}</h2><p>{t('Drafts only — nothing below has been posted.')}</p></div><button type="button" onClick={()=>void load(page)}>{t('Refresh')}</button></div>
      {loading?<p>{t('Loading review queue…')}</p>:error?<p className="review-queue__error">{error}</p>:!data.items.length?<div className="review-queue__empty"><CheckCircle2 size={22}/><strong>{t('No pending operations')}</strong><span>{t('Your review queue is clear.')}</span></div>:<div className="review-queue__timeline">
        {pagination('top')}
        <details className="review-queue__file-manager"><summary><FileSpreadsheet size={14}/>{t('Manage imported files')}<small>{formatDisplayInteger(data.batches.length,language)}</small></summary><div>{data.batches.map(batch=><article key={batch.id}><span><strong>{batch.filename}</strong><small>{formatDisplayInteger(batch.pending_count,language)} {t('awaiting review')}</small></span><button type="button" onClick={()=>setDeleting(batch)}><Trash2 size={13}/>{t('Delete File')}</button></article>)}</div></details>
        {hasFilters?<div className="review-queue__filter-status"><span>{t('Filters applied')} · {formatDisplayInteger(data.total,language)} {t('operations')}</span><button type="button" onClick={()=>{setFilters({});setPage(1)}}>{t('Clear filters')}</button></div>:null}
        <div className="review-queue__table-wrap"><table className="review-queue__table"><thead><tr>
          <th><FilterHeader label={t('Sequence')} active={Boolean(filters.reference)}><label>{t('Operation number')}<input value={filters.reference??''} onChange={event=>setFilter('reference',event.target.value)} placeholder="000000001" inputMode="numeric"/></label></FilterHeader></th>
          <th><FilterHeader label={t('Type')} active={Boolean(filters.operationType)}><label>{t('Operation type')}<select value={filters.operationType??''} onChange={event=>setFilter('operationType',event.target.value)}><option value="">{t('All')}</option>{OPERATION_TYPES.map(type=><option key={type} value={type}>{t(type)}</option>)}</select></label></FilterHeader></th>
          <th><FilterHeader label={t('Message text')} active={Boolean(filters.message)}><label>{t('Search message')}<input value={filters.message??''} onChange={event=>setFilter('message',event.target.value)} placeholder={t('Bank, account or text')}/></label></FilterHeader></th>
          <th><FilterHeader label={t('Date & Time')} active={Boolean(filters.dateFrom||filters.dateTo)}><label>{t('From')}<input type="date" value={filters.dateFrom??''} onChange={event=>setFilter('dateFrom',event.target.value)}/></label><label>{t('To')}<input type="date" value={filters.dateTo??''} onChange={event=>setFilter('dateTo',event.target.value)}/></label></FilterHeader></th>
          <th><FilterHeader label={t('Amount')} active={Boolean(filters.amountMin||filters.amountMax||filters.amountState)}><label>{t('Amount status')}<select value={filters.amountState??''} onChange={event=>setFilter('amountState',event.target.value as PendingReviewFilters['amountState'])}><option value="">{t('All')}</option><option value="present">{t('Amount found')}</option><option value="missing">{t('Amount not found')}</option></select></label><span className="review-queue__filter-range"><label>{t('Minimum')}<input type="number" min="0" step="0.01" value={filters.amountMin??''} onChange={event=>setFilter('amountMin',event.target.value)}/></label><label>{t('Maximum')}<input type="number" min="0" step="0.01" value={filters.amountMax??''} onChange={event=>setFilter('amountMax',event.target.value)}/></label></span></FilterHeader></th>
          <th><FilterHeader label={t('Verification')} active={Boolean(filters.verification)}><label>{t('Verification')}<select value={filters.verification??''} onChange={event=>setFilter('verification',event.target.value as PendingReviewFilters['verification'])}><option value="">{t('All')}</option><option value="complete">{t('Complete')}</option><option value="review">{t('Needs review')}</option></select></label></FilterHeader></th>
          <th>{t('Actions')}</th>
        </tr></thead><tbody>{data.items.map(item=>{const{sender,body}=messageParts(item.description);const messageDir=messageDirection(body);const verified=verificationFor(item);const amount=displayedAmount(item);return <tr key={item.id}><td data-label={t('Sequence')}><span className="review-queue__reference">{displayOperationReference(item.operation_reference,item.id)}</span></td><td data-label={t('Type')}><select className="review-queue__type-select" aria-label={`${t('Operation type')} ${displayOperationReference(item.operation_reference,item.id)}`} value={item.operation_type??'Unclassified'} disabled={typeSaving.has(item.id)} onChange={event=>void changeOperationType(item,event.target.value)}>{OPERATION_TYPES.map(type=><option key={type} value={type}>{t(type)}</option>)}</select></td><td data-label={t('Message text')}><div className="review-queue__sms">{sender?<span className="review-queue__sender" dir="ltr">{sender}</span>:null}<small className="review-queue__message" dir={messageDir}>{body}</small></div></td><td data-label={t('Date & Time')}><time>{item.transaction_date?formatDateTime(item.transaction_date):t('Date Not Found')}</time></td><td data-label={t('Amount')}><strong className="review-queue__amount">{amount===null?t('Amount not found'):`${item.currency??''} ${formatDisplayNumber(amount,undefined,language)}`.trim()}</strong></td><td data-label={t('Verification')}><span className={`review-queue__verification ${verified?'is-complete':'is-review'}`}>{verified?<CheckCircle2 size={13}/>:<TriangleAlert size={13}/>}<strong>{t(verified?'Complete':'Needs review')}</strong><small>{t('Extraction confidence')} {formatDisplayInteger(confidencePercent(item.confidence),language)}%</small></span></td><td data-label={t('Actions')}><span className="review-queue__actions"><button className="is-ignore" type="button" onClick={()=>void ignore(item)}><EyeOff size={13}/>{t('Ignore')}</button><button type="button" onClick={()=>navigate(routeFor(item.operation_type,item.description),{state:{importedOperation:{...item,amount}}})}>{t('Review')} <ArrowRight size={14} style={direction==='rtl'?{transform:'rotate(180deg)'}:undefined}/></button></span></td></tr>})}</tbody></table></div>
        {pagination('bottom')}
      </div>}
    </section>
    {deleting&&<div className="review-delete-modal" role="dialog" aria-modal="true" aria-labelledby="queue-delete-title" onMouseDown={event=>{if(event.currentTarget===event.target&&!deleteBusy)setDeleting(null)}}><section><header><span><Trash2 size={18}/></span><div><h2 id="queue-delete-title">{t('Delete Imported File?')}</h2><p>{deleting.filename}</p></div><button type="button" aria-label={t('Close')} disabled={deleteBusy} onClick={()=>setDeleting(null)}><X size={16}/></button></header><div><strong>{t('All unposted operations from this file will leave the queue.')}</strong><p>{t('Previously posted accounting records and duplicate-protection fingerprints remain preserved.')}</p></div><footer><button type="button" disabled={deleteBusy} onClick={()=>setDeleting(null)}>{t('Keep File')}</button><button type="button" disabled={deleteBusy} onClick={()=>void removeDocument()}>{t(deleteBusy?'Deleting…':'Delete File')}</button></footer></section></div>}
  </section>
}
