import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { getAccountProfile, getUiPreferences, updateUiPreferences } from '../services/accountService'
import { saveUserProfile } from '../pages/userProfile'
import { useLanguage } from '../context/LanguageContext'
import { useTheme } from '../context/ThemeContext'

export default function BetaProfileInitializer(){const location=useLocation();const{setLanguage}=useLanguage();const{setTheme}=useTheme();useEffect(()=>{const params=new URLSearchParams(location.search);if(params.has('tester')){params.delete('tester');window.history.replaceState({},'',`${location.pathname}${params.size?`?${params}`:''}${location.hash}`)}},[location.pathname,location.search,location.hash]);useEffect(()=>{let cancelled=false;Promise.all([getAccountProfile(),getUiPreferences()]).then(async([profile,preferences])=>{if(cancelled)return;saveUserProfile({fullName:profile.full_name,email:profile.email},profile.id);setLanguage(profile.preferred_language);let theme=preferences.theme;if(!theme){const legacy=localStorage.getItem('theme');theme=legacy==='dark'?'dark':'light';await updateUiPreferences({theme})}if(cancelled)return;setTheme(theme);localStorage.removeItem('theme');localStorage.removeItem('wealthos-language')}).catch(()=>{/* Keep the last backend-authenticated cache while temporarily offline. */});return()=>{cancelled=true}},[setLanguage,setTheme]);return null}
