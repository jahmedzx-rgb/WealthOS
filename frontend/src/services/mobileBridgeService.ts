import { apiDelete, apiGet, apiPatch, apiPost } from './api'

export type MobileDevice={id:number;public_id:string;device_name:string;platform:string;status:'ACTIVE'|'REVOKED';sender_allowlist:string[];app_version:string|null;os_version:string|null;created_at:string;activated_at:string;last_seen_at:string|null;last_sync_at:string|null;revoked_at:string|null}
export type MobilePairing={pairing_id:string;pairing_secret:string;expires_at:string;sender_allowlist:string[]}
export type MobileHistoryMessage={source_id:string;sender:string;body:string;received_at:string}
export type MobileHistoryResult={accepted:number;captured:number;unparsed:number;duplicates:number;ignored:number;batch_id:number|null;review_required:boolean}
export type MobileReparseResult={checked:number;reparsed:number;remaining:number;batch_id?:number;incomplete:{checked:number;refreshed:number;remaining:number}}

export const getMobileDevices=()=>apiGet<MobileDevice[]>('/mobile/devices')
export const createMobilePairing=(senderAllowlist:string[])=>apiPost<MobilePairing>('/mobile/pairings',{sender_allowlist:senderAllowlist})
export const updateMobileDeviceSenders=(id:number,senderAllowlist:string[])=>apiPatch<MobileDevice>(`/mobile/devices/${id}/senders`,{sender_allowlist:senderAllowlist})
export const revokeMobileDevice=(id:number)=>apiDelete(`/mobile/devices/${id}`)
export const importMobileMessageHistory=(messages:MobileHistoryMessage[])=>apiPost<MobileHistoryResult>('/mobile/messages/history',{messages,history_sync:true})
export const reparseMobileMessages=(since='2026-11-01')=>apiPost<MobileReparseResult>(`/mobile/messages/reparse?limit=5000&since=${encodeURIComponent(since)}`,{})
export const repairIncompleteMobileMessages=(since='2026-11-01')=>apiPost<{checked:number;refreshed:number;remaining:number}>(`/mobile/messages/repair-incomplete?limit=5000&since=${encodeURIComponent(since)}`,{})
export const repairSpecificMobileOperations=(operationIds:number[])=>apiPost<{requested:number;found:number;refreshed:number;refreshed_ids:number[];unresolved_ids:number[]}>('/mobile/messages/repair-operations',{operation_ids:operationIds})
export const postConfirmedMobileDistributions=(since='2026-11-01')=>apiPost<{posted:number;skipped:number}>(`/mobile/messages/post-confirmed-distributions?since=${encodeURIComponent(since)}`,{})
