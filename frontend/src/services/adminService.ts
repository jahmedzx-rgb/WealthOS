import { apiGet, apiPatch, apiPost } from './api'

export type AdminOverview={application:string;version:string;total_users:number;active_users:number;active_sessions:number;pending_password_resets:number;email_configured:boolean;email_sender:string|null}
export type AdminUser={id:number;username:string|null;full_name:string;email:string;is_active:boolean;is_admin:boolean;created_at:string;updated_at:string}
export type AdminAudit={id:number;actor_user_id:number|null;target_user_id:number|null;action:string;details:Record<string,unknown>;created_at:string}
export type PasswordResetDelivery={delivery:'SENT'|'NOT_CONFIGURED'|'NO_REAL_EMAIL';expires_at:string;email:string;reset_url?:string}

export const getAdminOverview=()=>apiGet<AdminOverview>('/admin/overview')
export const getAdminUsers=()=>apiGet<AdminUser[]>('/admin/users')
export const createAdminUser=(user:Pick<AdminUser,'username'|'full_name'|'email'>)=>apiPost<AdminUser>('/admin/users',user)
export const updateAdminUser=(id:number,user:Pick<AdminUser,'username'|'full_name'|'email'|'is_active'>)=>apiPatch<AdminUser>(`/admin/users/${id}`,user)
export const sendAdminPasswordReset=(id:number)=>apiPost<PasswordResetDelivery>(`/admin/users/${id}/password-reset`,{})
export const revokeAdminUserSessions=(id:number)=>apiPost<{revoked:boolean}>(`/admin/users/${id}/revoke-sessions`,{})
export const getAdminAuditLog=()=>apiGet<AdminAudit[]>('/admin/audit-log')
