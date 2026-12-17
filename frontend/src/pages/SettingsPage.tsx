import { ChevronRight, Coins, DatabaseBackup, LockKeyhole, Settings, ShieldCheck, Smartphone, UserRound, Users } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useEffect, useState } from 'react'
import PageHeader from '../components/ui/PageHeader'
import { loadUserProfile } from './userProfile'
import './SettingsPage.css'
import { useLanguage } from '../context/LanguageContext'
import { getAccountProfile } from '../services/accountService'

const sections = [
  { to: '/settings/profile', title: 'Profile', copy: 'Manage your name and account email.', icon: UserRound },
  { to: '/settings/security', title: 'Sign-in & Password', copy: 'Manage your password and recovery code.', icon: LockKeyhole },
  { to: '/settings/currencies', title: 'Currencies', copy: 'Choose reporting and transaction currencies.', icon: Coins },
  { to: '/settings/data-account', title: 'Data & Account', copy: 'Download a backup or permanently delete your account.', icon: DatabaseBackup },
  { to: '/settings/mobile-connections', title: 'Mobile Connections', copy: 'Pair WealthOS Connect and manage financial SMS access.', icon: Smartphone },
]

export default function SettingsPage() {
  const profile = loadUserProfile()
  const[username,setUsername]=useState('')
  const[isAdmin,setIsAdmin]=useState(false)
  useEffect(()=>{getAccountProfile().then(account=>{setUsername(account.username??'');setIsAdmin(account.is_admin)}).catch(()=>{setUsername('');setIsAdmin(false)})},[])
  const {t}=useLanguage()
  return <section className="settings-page">
    <PageHeader title={t('Settings')} subtitle={t('Manage your account, security, and financial preferences.')} icon={Settings}/>
    <div className="settings-page__metrics"><article><span>{t('Client / Display Name')}</span><strong>{profile.fullName}</strong><small>{username?`Login: ${username}`:profile.email}</small></article><article><span>{t('Account security')}</span><strong>{t('Protected')}</strong><small>{t('Password recovery available')}</small></article><article><span>{t('Workspace')}</span><strong>{t('Personal')}</strong><small>{profile.email}</small></article></div>
    <section className="settings-page__panel"><div><h2>{t('Settings center')}</h2><p>{t('Select what you want to manage.')}</p></div>{sections.map(item=>{const Icon=item.icon;return <Link to={item.to} key={item.to}><span><Icon size={18}/></span><div><strong>{t(item.title)}</strong><small>{t(item.copy)}</small></div><ChevronRight size={17}/></Link>})}{isAdmin&&<Link to="/admin"><span><Users size={18}/></span><div><strong>{t('Control Panel')}</strong><small>{t('Manage users, sessions, and password recovery.')}</small></div><ChevronRight size={17}/></Link>}</section>
    <aside className="settings-page__notice"><ShieldCheck size={18}/><div><strong>{t('Privacy First')}</strong><small>{t('Your financial records are owned by your account. You can download a backup or permanently delete them at any time.')}</small></div></aside>
  </section>
}
