import { apiDelete, apiGet, apiPatch, apiPost } from './api'

export type SavedImportOperation = { id:number; operation_reference:string; operation_type:string; expense_category?:'HOUSE_MAID'|null; manual_operation_type:string|null; description:string; amount:number|null; currency:string|null; transaction_date:string|null; card_last4:string|null; confidence:number; source_text:string; status:string; matched_entity_type:string|null; matched_entity_id:number|null; posting_reference:string|null; posted_at:string|null }
export type SavedImportBatch = { id:number; filename:string; file_size:number; file_type:string; status:string; created_at:string; next_reminder_at:string; reminder_due:boolean; operations:SavedImportOperation[] }
export type PendingReviewItem = SavedImportOperation&{filename:string;batch_id:number}
export type PendingReviewBatch = {id:number;filename:string;pending_count:number}
export type PendingReviewPage = {items:PendingReviewItem[];batches:PendingReviewBatch[];page:number;page_size:number;pages:number;total:number;fields_detected:number;reminders_due:number}
export type PendingReviewFilters = {operationType?:string;dateFrom?:string;dateTo?:string;amountMin?:string;amountMax?:string;amountState?:'present'|'missing';verification?:'complete'|'review';message?:string;reference?:string}

export function getPendingImportBatches(){return apiGet<SavedImportBatch[]>('/imports/batches/pending')}
export function getPendingReviewPage(page=1,pageSize=50,filters:PendingReviewFilters={}){const params=new URLSearchParams({page:String(page),page_size:String(pageSize)});const entries:Record<string,string|undefined>={operation_type:filters.operationType,date_from:filters.dateFrom,date_to:filters.dateTo,amount_min:filters.amountMin,amount_max:filters.amountMax,amount_state:filters.amountState,verification:filters.verification,message:filters.message?.trim(),reference:filters.reference?.trim()};Object.entries(entries).forEach(([key,value])=>{if(value)params.set(key,value)});return apiGet<PendingReviewPage>(`/imports/operations/pending-page?${params.toString()}`)}
export function getPendingReviewSummary(){return getPendingReviewPage(1,10)}
export function reclassifyPendingTransfers(){return apiPost<{checked:number;reclassified:number;reclassified_ids:number[]}>('/mobile/messages/reclassify-transfers?since=2026-11-01&limit=5000',{})}
export function getImportBatches(){return apiGet<SavedImportBatch[]>('/imports/batches')}
export function deleteImportBatch(id:number){return apiDelete(`/imports/batches/${id}`)}
export function updateImportedOperation(id:number,status:'IGNORED'){return apiPatch<{id:number;status:string}>(`/imports/operations/${id}/${status}`)}
export function updateImportedOperationType(id:number,operationType:string){return apiPatch<SavedImportOperation>(`/imports/operations/${id}/type`,{operation_type:operationType})}
export function confirmImportedOperation(id:number,postingReference:string,matchedEntityType?:string,matchedEntityId?:number){return apiPost<{id:number;status:string;posting_reference:string}>(`/imports/operations/${id}/confirm`,{posting_reference:postingReference,matched_entity_type:matchedEntityType,matched_entity_id:matchedEntityId})}
export type VerifiedQueueLink = {operation_id: number; journal_id: number}

export function reconcilePostedQueue(dateFrom: string, dateTo: string, preview: boolean, verifiedLinks: VerifiedQueueLink[] = []) {
  return apiPost<{pending: number; matched: number; linked: number; emirates_sadad: number; emirates_journals: number; emirates_linked_journals: number; emirates_total_journals: number; emirates_purchases: number}>(
    '/imports/operations/reconcile-posted', {date_from: dateFrom, date_to: dateTo, preview, verified_links: verifiedLinks})
}
