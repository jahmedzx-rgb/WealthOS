import { useEffect, useState } from 'react'

import wealthosIcon from '../../../assets/branding/wealthos-app-icon.svg'

import { getAccountProfile } from '../services/accountService'
import {
  getAdminAuditLog,
  getAdminOverview,
  getAdminUsers,
  createAdminUser,
  revokeAdminUserSessions,
  sendAdminPasswordReset,
  updateAdminUser,
  type AdminAudit,
  type AdminOverview,
  type AdminUser,
} from '../services/adminService'

const blank: AdminOverview = { application: 'WealthOS', version: '—', total_users: 0, active_users: 0, active_sessions: 0, pending_password_resets: 0, email_configured: false, email_sender: null }

export default function AdminStandaloneApp() {
  const [ar, setAr] = useState(false)
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [overview, setOverview] = useState(blank)
  const [users, setUsers] = useState<AdminUser[]>([])
  const [drafts, setDrafts] = useState<Record<number, AdminUser>>({})
  const [audit, setAudit] = useState<AdminAudit[]>([])
  const [busy, setBusy] = useState<number | null>(null)
  const [notice, setNotice] = useState('')
  const [resetLink, setResetLink] = useState('')
  const [newUser, setNewUser] = useState({ username: '', full_name: '', email: '' })
  const [operator, setOperator] = useState({ username: 'admin', email: '' })
  const [toolSearch, setToolSearch] = useState('')

  const text = ar ? {
    title: 'مركز إدارة المستخدمين', subtitle: 'نظام خلفي مستقل لإدارة الوصول واستعادة الحسابات.', back: 'العودة إلى WealthOS', users: 'المستخدمون', active: 'المستخدمون النشطون', sessions: 'الجلسات النشطة', resets: 'روابط الاستعادة', email: 'خدمة البريد', ready: 'مهيأة', unavailable: 'غير مهيأة', refresh: 'تحديث', identity: 'هوية المستخدم', status: 'الوصول', actions: 'إجراءات المدير', save: 'حفظ', reset: 'تغيير كلمة المرور', revoke: 'إنهاء الجلسات', administrator: 'مدير', member: 'مستخدم', enabled: 'مسموح', audit: 'سجل إجراءات المدير', forbidden: 'هذه اللوحة متاحة للمدير فقط.', copy: 'نسخ الرابط', copied: 'تم نسخ الرابط الآمن.', temporary: 'رابط الاستعادة المؤقت', noAudit: 'لا توجد إجراءات مسجلة بعد.', saved: 'تم حفظ بيانات المستخدم.', revoked: 'تم إنهاء جلسات المستخدم.', emailSent: 'تم إرسال رابط الاستعادة إلى البريد.', fallback: 'الإرسال البريدي غير مهيأ؛ استخدم الرابط الآمن أدناه.', loading: 'جارٍ تحميل مركز الإدارة…', editHelp: 'منح أو سحب الوصول، وتعديل الهوية، واستعادة كلمة المرور.', addUser: 'إضافة مستخدم', username: 'اسم الدخول', fullName: 'اسم المستخدم', create: 'إنشاء ومنح الوصول', created: 'تم إنشاء المستخدم. أنشئ له رابط تغيير كلمة المرور من الجدول.'
  } : {
    title: 'User Administration Center', subtitle: 'An independent back office for access and account recovery.', back: 'Back to WealthOS', users: 'Users', active: 'Active users', sessions: 'Active sessions', resets: 'Pending reset links', email: 'Email service', ready: 'Configured', unavailable: 'Not configured', refresh: 'Refresh', identity: 'User identity', status: 'Access', actions: 'Administrator actions', save: 'Save', reset: 'Change password', revoke: 'Revoke sessions', administrator: 'Administrator', member: 'Member', enabled: 'Granted', audit: 'Administrator audit log', forbidden: 'This control panel is available to administrators only.', copy: 'Copy link', copied: 'Secure link copied.', temporary: 'Temporary reset link', noAudit: 'No administrative actions yet.', saved: 'User details saved.', revoked: 'User sessions revoked.', emailSent: 'Password reset link sent by email.', fallback: 'Email delivery is not configured; use the secure link below.', loading: 'Loading administration center…', editHelp: 'Grant or revoke access, edit identity, and recover passwords.', addUser: 'Add user', username: 'Login name', fullName: 'Display name', create: 'Create and grant access', created: 'User created. Create a password reset link from the table.'
  }

  async function load() {
    setNotice('')
    try {
      const profile = await getAccountProfile()
      const arabic = profile.preferred_language === 'ar'
      setOperator({ username: profile.username ?? profile.full_name, email: profile.email })
      setAr(arabic)
      document.documentElement.lang = arabic ? 'ar' : 'en'
      document.documentElement.dir = arabic ? 'rtl' : 'ltr'
      if (!profile.is_admin) { setAllowed(false); return }
      setAllowed(true)
      const [nextOverview, nextUsers, nextAudit] = await Promise.all([getAdminOverview(), getAdminUsers(), getAdminAuditLog()])
      setOverview(nextOverview)
      setUsers(nextUsers)
      setDrafts(Object.fromEntries(nextUsers.map(user => [user.id, { ...user }])))
      setAudit(nextAudit)
    } catch (error) {
      setAllowed(false)
      setNotice(error instanceof Error ? error.message : 'Unable to load the control panel.')
    }
  }

  useEffect(() => { void load() }, [])

  function edit(id: number, field: keyof AdminUser, value: string | boolean) {
    setDrafts(current => ({ ...current, [id]: { ...current[id], [field]: value } }))
  }

  async function save(id: number) {
    const draft = drafts[id]
    if (!draft) return
    setBusy(id); setNotice('')
    try {
      await updateAdminUser(id, { username: draft.username ?? '', full_name: draft.full_name, email: draft.email, is_active: draft.is_active })
      setNotice(text.saved); await load()
    } catch (error) { setNotice(error instanceof Error ? error.message : 'Unable to save changes.') }
    finally { setBusy(null) }
  }

  async function reset(id: number) {
    setBusy(id); setNotice(''); setResetLink('')
    try {
      const result = await sendAdminPasswordReset(id)
      setResetLink(result.reset_url ?? '')
      setNotice(result.delivery === 'SENT' ? text.emailSent : text.fallback)
      await load()
    } catch (error) { setNotice(error instanceof Error ? error.message : 'Unable to create reset link.') }
    finally { setBusy(null) }
  }

  async function revoke(id: number) {
    setBusy(id); setNotice('')
    try { await revokeAdminUserSessions(id); setNotice(text.revoked); await load() }
    catch (error) { setNotice(error instanceof Error ? error.message : 'Unable to revoke sessions.') }
    finally { setBusy(null) }
  }

  async function create() {
    setBusy(0); setNotice('')
    try {
      await createAdminUser(newUser)
      setNewUser({ username: '', full_name: '', email: '' })
      setNotice(text.created)
      await load()
    } catch (error) { setNotice(error instanceof Error ? error.message : 'Unable to create user.') }
    finally { setBusy(null) }
  }

  if (allowed === null) return <main className="standalone-state"><img className="brand-mark" src={wealthosIcon} alt="WealthOS"/><p>{text.loading}</p></main>
  if (!allowed) return <main className="standalone-state"><img className="brand-mark" src={wealthosIcon} alt="WealthOS"/><h1>{text.forbidden}</h1>{notice && <p>{notice}</p>}<a href="/home">{text.back}</a></main>

  const toolGroups = [
    { title: ar ? 'إدارة الحسابات' : 'ACCOUNT MANAGEMENT', tools: [
      { icon: '＋', label: text.addUser, copy: ar ? 'إنشاء حساب جديد ومنحه الوصول' : 'Create a new account and grant access', href: '#create-user' },
      { icon: '👥', label: text.users, copy: text.editHelp, href: '#users' },
      { icon: '🔑', label: ar ? 'كلمات المرور' : 'Password & Recovery', copy: ar ? 'إرسال رابط آمن لتعيين كلمة مرور' : 'Issue a secure password reset link', href: '#users' },
      { icon: '⛔', label: ar ? 'سحب الوصول' : 'Access Control', copy: ar ? 'تعطيل الحساب وإنهاء جلساته' : 'Disable accounts and revoke sessions', href: '#users' },
    ]},
    { title: ar ? 'الأمان والمراقبة' : 'SECURITY & MONITORING', tools: [
      { icon: '◉', label: text.sessions, copy: ar ? 'مراقبة الجلسات النشطة وإنهاؤها' : 'Monitor and revoke active sessions', href: '#users' },
      { icon: '✉', label: text.email, copy: overview.email_configured ? text.ready : text.unavailable, href: '#service-info' },
      { icon: '☷', label: text.audit, copy: ar ? 'مراجعة جميع إجراءات المدير' : 'Review every administrator action', href: '#audit' },
      { icon: '↻', label: text.refresh, copy: ar ? 'تحديث بيانات لوحة الإدارة' : 'Refresh administration data', href: '#top' },
    ]},
  ]

  return <div className="cpanel" id="top">
    <header className="cpanel__masthead"><div className="cpanel__logo"><img src={wealthosIcon} alt="WealthOS"/><strong>WealthOS</strong><em>cPanel</em></div><div className="cpanel__account"><span>{operator.username}</span><a href="/home">{text.back}</a></div></header>
    <nav className="cpanel__nav"><a href="#top">HOME</a><a href="#users">USERS</a><a href="#create-user">ACCESS</a><a href="#audit">SECURITY</a><button type="button" onClick={() => void load()}>{text.refresh.toUpperCase()}</button></nav>
    <div className="cpanel__layout">
      <main className="cpanel__main">
        <label className="cpanel__search"><span>⌕</span><input value={toolSearch} onChange={event => setToolSearch(event.target.value)} placeholder={ar ? 'ابحث عن وظيفة إدارية...' : 'Find functions quickly by typing here.'}/></label>
        {toolGroups.map(group => { const tools = group.tools.filter(tool => `${tool.label} ${tool.copy}`.toLowerCase().includes(toolSearch.toLowerCase())); return tools.length ? <section className="tool-group" key={group.title}><header><span>{group.title}</span><b>−</b></header><div className="tool-grid">{tools.map(tool => <a href={tool.href} key={tool.label}><i>{tool.icon}</i><div><strong>{tool.label}</strong><small>{tool.copy}</small></div></a>)}</div></section> : null })}
        {notice && <div className="control-panel__notice">{notice}</div>}
        {resetLink && <div className="control-panel__reset"><div><strong>{text.temporary}</strong><code dir="ltr">{resetLink}</code></div><button type="button" onClick={() => void navigator.clipboard.writeText(resetLink).then(() => setNotice(text.copied))}>{text.copy}</button></div>}
        <section className="admin-module create-user" id="create-user"><header><h2>{text.addUser}</h2><p>{ar ? 'ينشأ الحساب بلا كلمة مرور معروفة، ثم ترسل له رابطًا آمنًا لتعيينها.' : 'The account starts without a known password; then you send a secure link to set it.'}</p></header><form onSubmit={event => { event.preventDefault(); void create() }}><label><span>{text.username}</span><input required minLength={3} value={newUser.username} onChange={event => setNewUser(current => ({ ...current, username: event.target.value }))} dir="ltr"/></label><label><span>{text.fullName}</span><input required value={newUser.full_name} onChange={event => setNewUser(current => ({ ...current, full_name: event.target.value }))}/></label><label><span>Email</span><input required type="email" value={newUser.email} onChange={event => setNewUser(current => ({ ...current, email: event.target.value }))} dir="ltr"/></label><button disabled={busy === 0} type="submit">{text.create}</button></form></section>
        <section className="admin-module" id="users"><header><h2>{text.users}</h2><p>{text.editHelp}</p></header><div className="table-wrap"><table><thead><tr><th>#</th><th>{text.identity}</th><th>Email</th><th>{text.status}</th><th>{text.actions}</th></tr></thead><tbody>{users.map(user => { const draft = drafts[user.id] ?? user; return <tr key={user.id}><td>{user.id}</td><td><div className="identity-fields"><input value={draft.username ?? ''} onChange={event => edit(user.id, 'username', event.target.value)} dir="ltr"/><input value={draft.full_name} onChange={event => edit(user.id, 'full_name', event.target.value)}/><small>{user.is_admin ? text.administrator : text.member}</small></div></td><td><input className="email-field" type="email" value={draft.email} onChange={event => edit(user.id, 'email', event.target.value)} dir="ltr"/></td><td><label className="status-toggle"><input type="checkbox" checked={draft.is_active} disabled={user.is_admin} onChange={event => edit(user.id, 'is_active', event.target.checked)}/><span>{text.enabled}</span></label></td><td><div className="row-actions"><button disabled={busy === user.id} onClick={() => void save(user.id)}>{text.save}</button><button disabled={busy === user.id} onClick={() => void reset(user.id)}>{text.reset}</button><button disabled={busy === user.id} onClick={() => void revoke(user.id)}>{text.revoke}</button></div></td></tr> })}</tbody></table></div></section>
        <section className="admin-module" id="audit"><header><h2>{text.audit}</h2></header><div className="audit-list">{audit.length ? audit.map(item => <article key={item.id}><strong>{item.action.replaceAll('_', ' ')}</strong><span>{new Date(item.created_at).toLocaleString(ar ? 'ar-SA' : 'en-GB')}</span><code>#{item.target_user_id ?? '—'}</code></article>) : <p>{text.noAudit}</p>}</div></section>
      </main>
      <aside className="cpanel__sidebar" id="service-info">
        <section><header>{ar ? 'معلومات عامة' : 'GENERAL INFORMATION'}</header><dl><dt>{ar ? 'المستخدم الحالي' : 'CURRENT USER'}</dt><dd>{operator.username}</dd><dt>EMAIL</dt><dd>{operator.email}</dd><dt>{ar ? 'التطبيق' : 'APPLICATION'}</dt><dd>{overview.application}</dd><dt>{ar ? 'الإصدار' : 'VERSION'}</dt><dd>{overview.version}</dd><dt>{ar ? 'الاستضافة' : 'HOSTING'}</dt><dd>Render · Production</dd></dl></section>
        <section><header>{ar ? 'الإحصائيات' : 'STATISTICS'}</header><div className="stat"><span>{text.users}</span><b>{overview.total_users}</b><i style={{width:`${Math.min(overview.total_users * 20, 100)}%`}}/></div><div className="stat"><span>{text.active}</span><b>{overview.active_users}</b><i style={{width:`${overview.total_users ? overview.active_users / overview.total_users * 100 : 0}%`}}/></div><div className="stat"><span>{text.sessions}</span><b>{overview.active_sessions}</b><i style={{width:`${Math.min(overview.active_sessions * 15, 100)}%`}}/></div><div className="stat"><span>{text.resets}</span><b>{overview.pending_password_resets}</b><i style={{width:`${Math.min(overview.pending_password_resets * 20, 100)}%`}}/></div></section>
        <section><header>{ar ? 'حالة الخدمات' : 'SERVICE STATUS'}</header><p className={overview.email_configured ? 'service-ok' : 'service-warn'}><b>●</b> {text.email}: {overview.email_configured ? text.ready : text.unavailable}</p><p className="service-ok"><b>●</b> API: Online</p><p className="service-ok"><b>●</b> Database: Online</p></section>
      </aside>
    </div>
  </div>
}
