import { useEffect, useState } from 'react'
import { ArrowDown, ArrowRight, ArrowUp, FileSearch, Send, Settings2, Sparkles, X, Zap } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { operationEngine } from '../../operations/operationEngine'
import { getPendingImportBatches } from '../../services/importReviewService'
import Card from '../ui/Card'
import './Operations.css'
import { useLanguage } from '../../context/LanguageContext'
import { getAccountPreferences, updateAccountPreferences } from '../../services/accountService'
import { formatDisplayInteger } from '../../utils/localeFormat'

function getNineQuickActionIds(preferred: string[] = []) {
  const availableIds = operationEngine.getAll().filter((item)=>item.status==='active').map((item) => item.id)
  return [...new Set([...preferred, ...operationEngine.getQuickActions().map((item) => item.id), ...availableIds])]
    .filter((id) => availableIds.includes(id))
    .slice(0, 9)
}

export default function Operations() {
  const {language,t,direction}=useLanguage()
  const navigate = useNavigate()
  const [command, setCommand] = useState('')
  const [commandOpen, setCommandOpen] = useState(false)
  const [quickActionIds,setQuickActionIds]=useState(()=>getNineQuickActionIds())
  const [customizeOpen,setCustomizeOpen]=useState(false)
  const [savingPreferences,setSavingPreferences]=useState(false)
  const [pendingReviewCount, setPendingReviewCount] = useState(0)

  useEffect(()=>{getPendingImportBatches().then((batches)=>setPendingReviewCount(batches.reduce((total,batch)=>total+batch.operations.filter((item)=>item.status==='PENDING').length,0))).catch(()=>undefined)},[])
  useEffect(()=>{getAccountPreferences().then((value)=>setQuickActionIds(getNineQuickActionIds(value.quick_action_ids??[]))).catch(()=>undefined)},[])

  const quickActions=quickActionIds.map((id)=>operationEngine.get(id)).filter((item): item is NonNullable<typeof item>=>item!==null)
  const customizableActions=[...quickActions,...operationEngine.getAll().filter((action)=>action.status==='active'&&!quickActionIds.includes(action.id)).sort((a,b)=>a.order-b.order)]
  const toggleQuickAction=(id:string)=>setQuickActionIds((current)=>current.includes(id)?current:getNineQuickActionIds([...current.slice(0,8),id]))
  const moveQuickAction=(id:string,direction:-1|1)=>setQuickActionIds((current)=>{const index=current.indexOf(id);const target=index+direction;if(index<0||target<0||target>=current.length)return current;const next=[...current];[next[index],next[target]]=[next[target],next[index]];return next})
  const saveQuickActions=async()=>{setSavingPreferences(true);try{await updateAccountPreferences(quickActionIds);setCustomizeOpen(false)}finally{setSavingPreferences(false)}}

  return <Card icon={Zap} title="Quick Actions" action={<div className="operations__header-actions"><button className="operations__customize" type="button" aria-label="Customize Quick Actions" title="Customize Quick Actions" onClick={()=>setCustomizeOpen(true)}><Settings2 size={15}/></button><button className="operations__view-all" type="button" onClick={() => navigate('/operations')}>{t('View all')}<ArrowRight size={16} style={direction==='rtl'?{transform:'rotate(180deg)'}:undefined}/></button></div>}>
    <div className="operations">{quickActions.map((action) => { if(!action)return null;const Icon=action.icon; return <button key={action.id} className="operations__card" type="button" onClick={() => navigate(action.route)}><div className="operations__icon"><Icon size={18}/></div><span>{t(action.title)}</span></button> })}</div>

    {customizeOpen&&<div className="operations__customize-modal" role="dialog" aria-modal="true" aria-labelledby="customize-actions-title" onMouseDown={(event)=>{if(event.currentTarget===event.target)setCustomizeOpen(false)}}><section><header><div><small>Personal Workspace</small><h3 id="customize-actions-title">Customize Quick Actions</h3><p>All {customizableActions.length} operations are available. Keep 9 visible and ordered by priority.</p></div><button type="button" aria-label="Close" onClick={()=>setCustomizeOpen(false)}><X size={17}/></button></header><div className="operations__customize-list">{customizableActions.map((action)=>{const Icon=action.icon;const selected=quickActionIds.includes(action.id);const index=quickActionIds.indexOf(action.id);return <article className={selected?'is-selected':''} key={action.id}><button className="operations__customize-toggle" type="button" onClick={()=>toggleQuickAction(action.id)}><span><Icon size={16}/></span><div><strong>{action.title}</strong><small>{action.description} · {action.status}</small></div><i>{selected?'Shown':'Replace Last'}</i></button>{selected&&<nav><button type="button" aria-label={`Move ${action.title} up`} disabled={index===0} onClick={()=>moveQuickAction(action.id,-1)}><ArrowUp size={13}/></button><button type="button" aria-label={`Move ${action.title} down`} disabled={index===quickActionIds.length-1} onClick={()=>moveQuickAction(action.id,1)}><ArrowDown size={13}/></button></nav>}</article>})}</div><footer><span>{customizableActions.length} Available · 9 Shown · Ordered by priority</span><button type="button" disabled={savingPreferences||quickActionIds.length!==9} onClick={()=>void saveQuickActions()}>{savingPreferences?'Saving…':'Save Layout'}</button></footer></section></div>}

    <section className="operations__import">
      <div className="operations__tools-row">{pendingReviewCount>0?<Link className="operations__pending" to="/accounting/review-queue"><span><i/>{formatDisplayInteger(pendingReviewCount,language)} {t('operations awaiting review')}</span><ArrowRight size={13}/></Link>:<span className="operations__pending operations__pending--empty"><span>{t('No pending reviews')}</span></span>}<button className="operations__command-trigger" type="button" onClick={()=>setCommandOpen(true)}><FileSearch size={13}/> {t('Or describe a transaction')}</button></div>
      {commandOpen&&<div className="operations__command-modal" role="dialog" aria-modal="true" aria-labelledby="quick-command-title" onMouseDown={(event)=>{if(event.currentTarget===event.target)setCommandOpen(false)}}>
        <section><header><div><small>Quick Operation</small><h3 id="quick-command-title">Describe A Transaction</h3></div><button type="button" aria-label="Close" onClick={()=>setCommandOpen(false)}><X size={17}/></button></header>
          <p>Tell WealthOS what you want to record, and we will take you to the matching operation.</p>
          <form onSubmit={(event)=>{event.preventDefault();if(command.trim()){setCommandOpen(false);navigate('/operations',{state:{command:command.trim()}})}}}>
            <Sparkles size={16}/><input autoFocus aria-label="Quick operation command" placeholder="Transfer SAR 5,000 from SAB to Al Rajhi" value={command} onChange={(event)=>setCommand(event.target.value)}/><button disabled={!command.trim()} type="submit"><Send size={15}/> Continue</button>
          </form>
        </section>
      </div>}
    </section>
  </Card>
}
