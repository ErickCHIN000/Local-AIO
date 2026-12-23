import { ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useState } from 'react'

const ID = 'local-aio'
let rest
function providerSyncMessage(result,key){
  if(!result||typeof result!=='object')return ''
  if(result.error)return result.error
  const row=result[key]
  if(!row)return ''
  return [row.error,...(Array.isArray(row.warnings)?row.warnings:[])].filter(Boolean).join(' | ')
}
async function refreshProviderMenu(){
  try { const profile=sdk.host?.state?.profile?.get?.()||'default'; await sdk.queryClient?.invalidateQueries?.({queryKey:['model-options',profile]}) } catch {}
}
const providers = [
  { id: 'strata', label: 'Strata' },
  { id: 'basalt', label: 'Basalt' },
  { id: 'llama-cpp', label: 'Llama.cpp' }
]
const tabs = [...providers, {id:'settings',label:'AIO Settings'}, {id:'model-hub',label:'Model Hub'}]
const green = '#22c55e'
const amber = '#f59e0b'

function Runtime({provider}) {
  const isLlama = provider === 'llama-cpp'
  const [status, setStatus] = useState(null)
  const [expanded, setExpanded] = useState(false)
  const [releases, setReleases] = useState([])
  const [includePre, setIncludePre] = useState(false)
  const [tag, setTag] = useState('')
  const [assetName, setAssetName] = useState('')
  const [cudart, setCudart] = useState(false)
  const [page, setPage] = useState(0)
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(false)
  const [catalogLoading, setCatalogLoading] = useState(false)
  const [error, setError] = useState('')
  const [statusError, setStatusError] = useState('')
  const [confirmUninstall,setConfirmUninstall] = useState(false)
  const [updateInfo, setUpdateInfo] = useState(null)
  const installed = status?.installed || []
  const job = status?.job
  const active = ['queued','downloading','extracting','preparing','checking','uninstalling','replacing'].includes(job?.state)
  const visible = releases.filter(r => (isLlama && includePre) || !r.prerelease)
  const release = visible.find(r => r.tag === tag) || visible[0]
  const asset = release?.builds?.find(b => b.name === assetName) || release?.builds?.[0]
  const matching = asset?.cudart
  const withCuda = Boolean(cudart && matching)
  const btn = (label,onClick,disabled,extra='',style)  => jsx('button',{
    type:'button', className:'rounded border border-(--ui-stroke-secondary) px-3 py-2 text-xs hover:bg-(--chrome-action-hover) disabled:opacity-50 '+extra,
    disabled,onClick,style,children:label
  })
  const selectClass = 'w-full rounded border border-(--ui-stroke-secondary) bg-(--background) px-3 py-2 text-sm text-foreground'
  const options = (items,value,label) => items.map(x=>jsx('option',{
    value:value(x),style:{backgroundColor:'var(--popover, var(--background, #181818))',color:'var(--popover-foreground, var(--foreground, #f5f5f5))'},
    children:label(x)
  },value(x)))
  const mb = n => (n/1048576).toFixed(1)+' MiB'
  async function loadCatalog(next,replace=false,refresh=false) {
    setCatalogLoading(true);setError('')
    try {
      const result=await rest('/'+provider+'/releases?page='+next+(refresh?'&refresh=true':''))
      if (!Array.isArray(result?.releases)) throw new Error(result?.detail || 'Runtime release API returned an unexpected response. Restart Hermes and retry.')
      setReleases(previous=>Array.from(new Map([...(replace?[]:previous),...result.releases].map(r=>[r.tag,r])).values()))
      setPage(next);setMore(Boolean(result.has_more))
    } catch(e){setError(e?.message||String(e))}
    finally{setCatalogLoading(false)}
  }
  useEffect(()=>{
    let stopped=false,timer
    async function poll(){
      try{
        const data=await rest('/'+provider+'/status')
        if (!Array.isArray(data?.installed) || !data.job) throw new Error(data?.detail || 'Runtime status API unavailable. Restart Hermes.')
        if(!stopped){setStatus(data);setStatusError('')}
      } catch(e){if(!stopped)setStatusError(e?.message||'Could not read runtime status.')}
      finally{if(!stopped)timer=setTimeout(poll,1600)}
    }
    poll()
    return()=>{stopped=true;clearTimeout(timer)}
  },[])
  useEffect(()=>{
    if(expanded && status && !installed.length && !active && !page && !catalogLoading) loadCatalog(1,true)
  },[expanded,Boolean(status),installed.length,active])
  const installedKey = installed.length === 1 ? installed[0].tag + '|' + installed[0].asset : ''
  useEffect(()=>{if(status && !active)refreshProviderMenu()},[installedKey,active])
  const pendingUpdate = !active && updateInfo?.checked && updateInfo.available &&
    installedKey === updateInfo.installed_tag + '|' + updateInfo.installed_asset
  useEffect(()=>{
    let cancelled=false,timer
    setUpdateInfo(null)
    if(!installedKey || active) return
    async function check(){
      try {
        const result=await rest('/'+provider+'/update-status')
        if(!cancelled)setUpdateInfo(result?.checked?result:null)
      }catch(e){if(!cancelled)setUpdateInfo(null)}
      finally{if(!cancelled)timer=setTimeout(check,180000)}
    }
    check()
    return()=>{cancelled=true;clearTimeout(timer)}
  },[provider,installedKey,active])
  async function operate(action) {
    if(active||busy||!status) return
    if(action==='install'&&(!release||!asset||installed.length))return
    if(action!=='install'&&!installed.length)return
    setBusy(true);setError('');setConfirmUninstall(false)
    try{
      const body=action==='install'?{tag:release.tag,asset:asset.name,...(isLlama?{cudart:withCuda,include_prereleases:includePre}:{})}:{}
      const next=await rest('/'+provider+'/'+action,{method:'POST',body})
      if(!next?.state) throw new Error(next?.detail||'Runtime operation returned an unexpected response.')
      setStatus(prev=>({installed:prev?.installed||[],job:next}))
      if(action==='uninstall'){setPage(0);setReleases([])}
    }catch(e){setError(e?.message||String(e))}
    finally{setBusy(false)}
  }
  const progress = job?.total?Math.min(100,Math.round((job.downloaded||0)*100/job.total)):0
  const installedLabel=installed.length?installed.map(r=>r.tag).join(', '):''
  const statusLabel=statusError?'Runtime status unavailable':!status?'Checking runtime…':installed.length?'Runtime Installed via AIO':'Runtime Not Installed via AIO'
  const highlighted=installed.length>0&&!statusError
  const jobText=({queued:'Checking release',checking:'Checking for updates',downloading:'Downloading',extracting:'Extracting',preparing:'Preparing',uninstalling:'Uninstalling',replacing:'Replacing previous runtime'})[job?.state]||'Working'
  return jsxs('div',{className:'rounded-md border flex flex-col '+(highlighted?'border-emerald-500/70 bg-emerald-500/5':'border-(--ui-stroke-secondary)'),
    style:highlighted?{borderColor:green,borderWidth:'1px',borderLeftWidth:'4px',borderStyle:'solid',backgroundColor:'rgba(34,197,94,0.12)'}:undefined,
    children:[
      jsxs('button',{type:'button','aria-expanded':expanded,onClick:()=>setExpanded(v=>!v),className:'flex w-full items-center justify-between gap-3 px-3 py-3 text-left',
        children:[jsxs('div',{className:'flex flex-col gap-1',children:[
          jsx('span',{className:'font-medium',children:'Runtime'}),
          jsx('span',{role:'status',className:'text-xs '+(highlighted?'text-emerald-500':'text-(--ui-text-tertiary)'),style:highlighted?{color:green,fontWeight:600}:undefined,children:statusLabel+(installedLabel?' · '+installedLabel:'')}),
          !expanded&&pendingUpdate?jsx('span',{className:'text-xs',style:{color:amber,fontWeight:600},children:'Update available: '+updateInfo.tag}):null,
          !expanded&&active?jsx('span',{className:'text-xs text-(--ui-text-tertiary)',children:jobText+(job?.total?' · '+progress+'%':'')}):null
        ]}),jsx('span',{'aria-hidden':true,className:'text-sm',children:expanded?'▾':'▸'})]}),
      expanded?jsxs('div',{className:'flex flex-col gap-3 border-t border-(--ui-stroke-secondary) p-3',children:[
        ...installed.map(row=>jsxs('div',{className:'rounded border border-(--ui-stroke-secondary) p-2 text-xs',children:[
          jsx('div',{className:'font-medium',children:row.tag+' · '+row.asset+(row.cudart?' · CUDA runtime included':'')}),
          jsx('div',{className:'break-all text-(--ui-text-tertiary)',children:row.path})
        ]},row.path)),
        installed.length?jsxs('div',{className:'flex flex-wrap items-center gap-2',children:[
          btn('Update',()=>operate('update'),active||busy||installed.length!==1,'',pendingUpdate?{backgroundColor:amber,color:'#221600',borderColor:amber,fontWeight:700}:undefined),
          pendingUpdate?jsx('span',{className:'text-xs',style:{color:amber},children:'Available: '+updateInfo.tag}):null,
          status?.storage==='legacy'?btn('Move Runtime to Persistent Storage',()=>operate('migrate'),active||busy||installed.length!==1):null,
          status?.storage==='legacy'?jsx('p',{className:'w-full text-xs',style:{color:amber},children:'Move this legacy runtime before replacing or updating the plugin. The model and config folders are not moved.'}):null,
          status?.storage==='persistent'?jsx('span',{className:'text-xs text-(--ui-text-tertiary)',children:'Stored in Hermes plugin data'}):null,
          btn('Uninstall',()=>setConfirmUninstall(true),active||busy,'text-red-500'),
          confirmUninstall?jsxs('div',{className:'w-full text-xs flex flex-col gap-2',children:[
            jsx('span',{children:'Remove the AIO-installed runtime files? Other providers, models and separate installations are untouched.'}),
            jsxs('div',{className:'flex gap-2',children:[btn('Confirm Uninstall',()=>operate('uninstall'),active||busy,'text-red-500'),btn('Cancel',()=>setConfirmUninstall(false),active||busy)]})
          ]}):null
        ]}):status&&!statusError?jsxs('div',{className:'flex flex-col gap-3',children:[
          isLlama?jsxs('label',{className:'flex items-center gap-2 text-xs',children:[
            jsx('input',{type:'checkbox',checked:includePre,disabled:active||busy,onChange:e=>{setIncludePre(e.target.checked);setTag('');setAssetName('');setCudart(false)}}),'Show prereleases as well as normal releases'
          ]}):null,
          jsx('label',{htmlFor:'aio-'+provider+'-release',className:'text-xs font-medium',children:'Release'}),
          jsx('select',{id:'aio-'+provider+'-release',className:selectClass,value:release?.tag||'',disabled:active||busy||!visible.length,
            onChange:e=>{setTag(e.target.value);setAssetName('');setCudart(false)},children:visible.length?options(visible,r=>r.tag,r=>r.tag+(r.prerelease?' (prerelease)':'')+(r.build_tag?' · '+r.build_tag:'')):jsx('option',{value:'',children:catalogLoading?'Loading releases…':error?'Release lookup failed':'No matching releases'})}),
          jsxs('div',{className:'flex flex-wrap gap-2',children:[btn('Refresh Releases',()=>loadCatalog(1,true,true),catalogLoading||active||busy),more?btn('Load More Releases',()=>loadCatalog(page+1),catalogLoading||active||busy):null]}),
          jsx('label',{htmlFor:'aio-'+provider+'-build',className:'text-xs font-medium',children:'Build type'}),
          jsx('select',{id:'aio-'+provider+'-build',className:selectClass,value:asset?.name||'',disabled:active||busy||!asset,
            onChange:e=>{setAssetName(e.target.value);setCudart(false)},children:asset?options(release.builds,b=>b.name,b=>b.type+' · '+mb(b.size)+' ('+b.name+')'):jsx('option',{value:'',children:release?'No Windows binary available':'Select a release first'})}),
          isLlama?jsxs('label',{className:'flex items-center gap-2 text-xs',children:[
            jsx('input',{type:'checkbox',checked:withCuda,disabled:active||busy||!matching,onChange:e=>setCudart(e.target.checked)}),
            matching?'Install matching CUDA runtime (cudart) · '+mb(matching.size):'CUDA runtime (cudart) not available for this build'
          ]}):null,
          provider==='strata'?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Includes the portable control package and selected model-specific engine.'}):provider==='basalt'?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Includes the official archive and a private Python environment. Requires a compatible NVIDIA driver and CUDA 13 cuBLAS.'}):null,
          asset?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Download: '+mb(asset.size+(withCuda?matching.size:0))+' · Installs inside Local AIO only.'}):null,
          jsx('div',{children:btn(active?'Installing…':'Install Runtime',()=>operate('install'),!asset||active||busy)})
        ]}):null,
        active?jsxs('div',{role:'status',className:'flex flex-col gap-1 text-xs',children:[
          jsx('span',{children:jobText+(job.current_asset?' '+job.current_asset:'')+(job.total?' · '+progress+'%':'')}),
          jsx('progress',{className:'w-full',max:100,...(job.total?{value:progress}:{})})
        ]}):null,
        job?.state==='complete'?jsx('p',{role:'status',className:'text-xs text-emerald-500',children:job.message}):null,
        error||statusError||job?.state==='failed'?jsx('p',{role:'alert',className:'text-xs text-red-500',children:error||statusError||job.message}):null
      ]}):null
    ]})
}


function StorageSettings() {
  const [settings,setSettings] = useState(null)
  const [saved,setSaved] = useState(null)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [notice,setNotice] = useState('')
  async function load() {
    setError('')
    try {
      const result=await rest('/settings')
      if (!result?.model_path || !result?.engine_paths || !result?.effective_paths) throw new Error(result?.detail || 'Could not load AIO settings. Restart Hermes and retry.')
      setSettings(result);setSaved(result)
    }catch(e){setError(e?.message||String(e))}
  }
  useEffect(()=>{load()},[])
  const inputClass='w-full rounded border border-(--ui-stroke-secondary) bg-(--background) px-3 py-2 text-sm text-foreground'
  const btn=(label,onClick,disabled)=>jsx('button',{type:'button',className:'rounded border border-(--ui-stroke-secondary) px-3 py-2 text-xs hover:bg-(--chrome-action-hover) disabled:opacity-50',onClick,disabled,children:label})
  const change=patch=>{setNotice('');setSettings(prev=>({...prev,...patch}))}
  const dirty=settings&&saved&&(settings.model_path!==saved.model_path || settings.split_paths!==saved.split_paths || JSON.stringify(settings.engine_paths)!==JSON.stringify(saved.engine_paths))
  async function save(){
    if(!settings||busy)return
    setBusy(true);setError('');setNotice('')
    try {
      const result=await rest('/settings',{method:'POST',body:{model_path:settings.model_path,split_paths:settings.split_paths,engine_paths:settings.engine_paths}})
      if(!result?.effective_paths)throw new Error(result?.detail||'Settings save failed.')
      setSettings(result);setSaved(result);setNotice('Settings saved.');await refreshProviderMenu()
        const issues=providers.map(p=>providerSyncMessage(result.provider_sync,p.id)).filter(Boolean);if(issues.length)setError(issues.join(' | '))
    }catch(e){setError(e?.message||String(e))}
    finally{setBusy(false)}
  }
  return jsxs('div',{className:'flex flex-col gap-3',children:[
    jsxs('div',{className:'rounded border border-(--ui-stroke-secondary) p-3 flex flex-col gap-2',children:[
        jsx('h4',{className:'font-medium',children:'Hugging Face authentication'}),
        jsx('p',{className:'text-xs',children:settings?.hf_auth_status==='configured'?'Hermes-managed token configured.':settings?.hf_auth_status==='invalid'?'Check the token in Hermes plugin settings.':'Anonymous public downloads. No token required.'}),
        jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'For authenticated or gated models, open Plugins → Local AIO → Settings, and enter your read-only Hugging Face token. AIO uses Hermes’ secret field; it never reads your existing HF CLI credentials.'}),
        jsx('div',{children:btn('Refresh Authentication Status',load,busy||dirty)})
      ]}),
      jsx('h4',{className:'font-medium',children:'Model download folders'}),
    jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Choose where AIO will save new model downloads. Changing a folder does not move or delete existing models.'}),
    settings?jsxs('div',{className:'flex flex-col gap-3',children:[
      jsx('label',{htmlFor:'aio-model-path',className:'text-xs font-medium',children:'Default model folder'}),
      jsx('input',{id:'aio-model-path',className:inputClass,type:'text',value:settings.model_path,disabled:busy,onChange:e=>change({model_path:e.target.value})}),
      jsx('div',{children:btn('Use Hermes default',()=>change({model_path:settings.default_model_path}),busy)}),
      jsxs('label',{className:'flex items-center gap-2 text-sm',children:[
        jsx('input',{type:'checkbox',checked:settings.split_paths,disabled:busy,onChange:e=>change({split_paths:e.target.checked})}),
        'Use separate model folders for each engine'
      ]}),
      settings.split_paths?jsxs('div',{className:'flex flex-col gap-3 rounded border border-(--ui-stroke-secondary) p-3',children:[
        jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Leave an engine folder empty to use its own subfolder of the default model folder.'}),
        ...providers.map(({id,label})=>jsxs('div',{className:'flex flex-col gap-1',children:[
          jsx('label',{htmlFor:'aio-model-path-'+id,className:'text-xs font-medium',children:label+' model folder'}),
          jsx('input',{id:'aio-model-path-'+id,className:inputClass,type:'text',value:settings.engine_paths[id]||'',placeholder:settings.model_path.replace(/[\\/]+$/,'')+'/'+id,disabled:busy,onChange:e=>change({engine_paths:{...settings.engine_paths,[id]:e.target.value}})})
        ]},id))
      ]}):null,
      jsxs('div',{className:'rounded border border-(--ui-stroke-secondary) p-3 text-xs flex flex-col gap-1',children:[
        jsx('span',{className:'font-medium',children:'AIO data and configuration'}),
        jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:'Settings: '+settings.data_path+'/settings.json'}),
        jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:'Configs: '+settings.config_path}),
        jsx('span',{className:'text-(--ui-text-tertiary)',children:'These stay in Hermes even if model downloads are moved elsewhere.'})
      ]}),
      jsxs('div',{className:'flex items-center gap-2',children:[btn(busy?'Saving...':'Save Settings',save,busy||!dirty),btn('Discard Changes',()=>{setSettings(saved);setError('');setNotice('')},busy||!dirty)]})
    ]}):!error?jsx('p',{role:'status',children:'Loading settings...'}):jsx('div',{children:btn('Retry',load,false)}),
    notice?jsx('p',{role:'status',style:{color:green},children:notice}):null,
    error?jsx('p',{role:'alert',className:'text-xs text-red-500',children:error}):null
  ]})
}

function ModelHub() {
  const [provider,setProvider]=useState('llama-cpp')
  const [query,setQuery]=useState('')
  const [searched,setSearched]=useState(null)
  const [models,setModels]=useState([])
  const [page,setPage]=useState(1)
  const [more,setMore]=useState(false)
  const [detail,setDetail]=useState(null)
  const [variant,setVariant]=useState('')
  const [sidecars,setSidecars]=useState([])
  const [settings,setSettings]=useState(null)
  const [job,setJob]=useState(null)
  const [loading,setLoading]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const active=['queued','checking','downloading','verifying','pausing'].includes(job?.state)
  const selectClass='w-full rounded border border-(--ui-stroke-secondary) bg-(--background) px-3 py-2 text-sm text-foreground'
  const optionStyle={backgroundColor:'var(--popover, var(--background, #181818))',color:'var(--popover-foreground, var(--foreground, #f5f5f5))'}
  const btn=(label,onClick,disabled,style)=>jsx('button',{type:'button',className:'rounded border border-(--ui-stroke-secondary) px-3 py-2 text-xs hover:bg-(--chrome-action-hover) disabled:opacity-50',onClick,disabled,style,children:label})
  const bytes=n=>n==null?'Unknown size':n>=1073741824?(n/1073741824).toFixed(2)+' GiB':(n/1048576).toFixed(1)+' MiB'
  const selected=detail?.variants.find(v=>v.id===variant)
  const selectedCompanions=detail?.sidecars.filter(v=>sidecars.includes(v.id))||[]
  const allFiles=[...(selected?.files||[]),...selectedCompanions.flatMap(x=>x.files),...(detail?.required||[])]
  const total=allFiles.every(f=>f.size!=null)?allFiles.reduce((n,f)=>n+f.size,0):null
  const folder=settings?.effective_paths?.[provider]
  const destination=folder&&detail?folder.replace(/[\\/]+$/,'')+'/'+detail.repo:null
  async function pollSettings(){
    try {const r=await rest('/settings');if(r?.effective_paths)setSettings(r)}catch(e){setError(e?.message||String(e))}
  }
  useEffect(()=>{
    let stopped=false,timer
    async function poll(){
      try{const r=await rest('/models/download-status');if(!stopped&&r?.state)setJob(r)}
      catch(e){if(!stopped)setError(e?.message||'Model Hub backend unavailable. Restart Hermes.')}
      finally{if(!stopped)timer=setTimeout(poll,1600)}
    }
    pollSettings();poll()
    return()=>{stopped=true;clearTimeout(timer)}
  },[])
  function changeProvider(value){
    setProvider(value);setModels([]);setDetail(null);setVariant('');setSidecars([]);setSearched(null);setMore(false);setError('')
  }
  async function search(next=1){
    if(loading||busy)return
    setLoading(true);setError('');setDetail(null);setVariant('');setSidecars([])
    try{
      const term=next===1?query:searched
      const res=await rest('/models/search?provider='+encodeURIComponent(provider)+'&q='+encodeURIComponent(term||'')+'&page='+next)
      if(!Array.isArray(res?.models))throw new Error(res?.detail||'Hugging Face search failed.')
      setModels(res.models);setPage(next);setMore(Boolean(res.has_more));setSearched(term||'')
    }catch(e){setError(e?.message||String(e))}
    finally{setLoading(false)}
  }
  async function openRepo(repo){
    setLoading(true);setError('');setDetail(null);setVariant('');setSidecars([])
    try{
      const res=await rest('/models/details?provider='+encodeURIComponent(provider)+'&repo='+encodeURIComponent(repo))
      if(!Array.isArray(res?.variants)||!Array.isArray(res?.sidecars))throw new Error(res?.detail||'Could not read repository files.')
      setDetail(res)
      setVariant(res.variants.length===1?res.variants[0].id:'')
      await pollSettings()
    }catch(e){setError(e?.message||String(e))}
    finally{setLoading(false)}
  }
  async function action(name){
    if(busy)return
    if(name==='download'&&(!selected||active||!destination||total==null))return
    setBusy(true);setError('')
    try{
      const body=name==='download'?{provider,repo:detail.repo,revision:detail.revision,variant,sidecars}:{}
      const res=await rest('/models/'+name,{method:'POST',body})
      if(!res?.state)throw new Error(res?.detail||'Model download operation failed.')
      setJob(res)
    }catch(e){setError(e?.message||String(e))}
    finally{setBusy(false)}
  }
  const progress=job?.total?Math.min(100,100*(job.downloaded||0)/job.total):0
  return jsxs('div',{className:'flex flex-col gap-4',children:[
    jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Search Hugging Face by model name or paste an exact repository URL. Results are filtered by real model files, not just repository tags.'}),
    jsxs('div',{className:'flex flex-col gap-2 rounded-md border border-(--ui-stroke-secondary) p-3',children:[
      jsx('label',{htmlFor:'aio-hub-provider',className:'text-xs font-medium',children:'Runtime compatibility'}),
      jsx('select',{id:'aio-hub-provider',className:selectClass,value:provider,disabled:loading||busy,onChange:e=>changeProvider(e.target.value),children:providers.map(p=>jsx('option',{value:p.id,style:optionStyle,children:p.label+' ('+({'llama-cpp':'GGUF',strata:'.strata',basalt:'.basalt'}[p.id])+')'},p.id))}),
      jsx('label',{htmlFor:'aio-hub-query',className:'text-xs font-medium',children:'Search Hugging Face'}),
      jsxs('div',{className:'flex items-center gap-2',children:[
        jsx('input',{id:'aio-hub-query',className:selectClass,type:'search',value:query,disabled:loading,placeholder:'Model name, owner/model, or Hugging Face URL',onChange:e=>setQuery(e.target.value),onKeyDown:e=>{if(e.key==='Enter')search(1)}}),
        btn(loading?'Loading...':'Search',()=>search(1),loading||busy)
      ]}),
      jsx('p',{className:'text-xs break-all text-(--ui-text-tertiary)',children:'Download folder: '+(folder||'Loading settings...')}),
      jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'File format compatibility is checked. Architecture, engine version, memory and optional sidecar support still vary by model.'}),
      provider==='strata'?jsx('p',{className:'text-xs',style:{color:amber},children:'Strata inference currently supports NemoChonk Nano; other Strata files can be downloaded for later use but cannot launch through AIO yet.'}):null
    ]}),
    job&&job.state!=='idle'?jsxs('div',{className:'flex flex-col gap-2 rounded border border-(--ui-stroke-secondary) p-3',children:[
      jsx('h4',{className:'font-medium',children:'Download status'}),
      jsx('span',{className:'text-xs break-all',children:job.repo+(job.label?' / '+job.label:'')}),
      jsx('span',{role:'status',className:'text-xs',style:job.state==='complete'?{color:green}:job.state==='failed'?{color:'#ef4444'}:undefined,children:job.state.charAt(0).toUpperCase()+job.state.slice(1)+': '+(job.message||'')}),
      job.current_file?jsx('span',{className:'text-xs break-all text-(--ui-text-tertiary)',children:job.current_file}):null,
      job.total?jsxs('div',{className:'flex flex-col gap-1 text-xs',children:[
        jsx('progress',{className:'w-full',max:100,value:progress}),
        jsx('span',{children:progress.toFixed(1)+'% - '+bytes(job.downloaded||0)+' / '+bytes(job.total)+(job.speed?' - '+bytes(job.speed)+'/s':'')})
      ]}):null,
      job.target?jsx('span',{className:'text-xs break-all text-(--ui-text-tertiary)',children:job.target}):null,
      active?jsx('div',{children:btn('Pause Download',()=>action('pause'),busy||job.state==='pausing')}):['paused','failed'].includes(job.state)?jsx('div',{children:btn('Resume Download',()=>action('resume'),busy)}):null
    ]}):null,
    searched!==null?jsxs('div',{className:'flex flex-col gap-2',children:[
      jsx('h4',{className:'font-medium',children:'Compatible repositories ('+models.length+')'}),
      models.length?jsx('div',{className:'flex flex-col gap-1 max-h-80 overflow-y-auto',children:models.map(m=>jsxs('button',{type:'button',disabled:loading||busy,onClick:()=>openRepo(m.repo),className:'rounded border border-(--ui-stroke-secondary) p-2 text-left hover:bg-(--chrome-action-hover)',style:detail?.repo===m.repo?{borderColor:'var(--ui-text-primary, currentColor)',backgroundColor:'var(--chrome-action-hover, rgba(128,128,128,.15))'}:undefined,children:[
        jsx('span',{className:'block break-all font-medium text-sm',children:m.repo}),
        jsx('span',{className:'text-xs text-(--ui-text-tertiary)',children:m.variants+' model variant'+(m.variants===1?'':'s')+' - '+Number(m.downloads||0).toLocaleString()+' downloads'+(m.gated?' - Gated':'')})
      ]},m.repo))}):jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'No compatible files found. Try another name or paste a repository URL.'}),
      more?jsx('div',{children:btn('Load More Results',()=>search(page+1),loading||busy)}):null
    ]}):null,
    detail?jsxs('div',{className:'flex flex-col gap-3 rounded-md border border-(--ui-stroke-secondary) p-3',children:[
      jsx('h4',{className:'font-medium break-all',children:detail.repo}),
      detail.gated?jsx('p',{className:'text-xs',style:{color:amber},children:'Gated repository. Set the optional Hermes-managed Hugging Face token in Local AIO plugin Settings and accept any required license on Hugging Face.'}):null,
      detail.truncated?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Showing the first available variants and sidecars.'}):null,
      jsx('label',{htmlFor:'aio-hub-variant',className:'text-xs font-medium',children:'Quantization / model variant'}),
      jsx('select',{id:'aio-hub-variant',className:selectClass,value:variant,disabled:busy||loading,onChange:e=>setVariant(e.target.value),children:[
        jsx('option',{value:'',style:optionStyle,children:'Select a variant'}),
        ...detail.variants.map(v=>jsx('option',{value:v.id,style:optionStyle,children:v.label+' - '+bytes(v.size)+(v.files.length>1?' ('+v.files.length+' shards)':'')},v.id))
      ]}),
      selected?jsxs('div',{className:'flex flex-col gap-1 text-xs',children:[
        jsx('span',{className:'font-medium',children:'Model files (all required shards selected automatically)'}),
        ...selected.files.map(f=>jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:f.name+' - '+bytes(f.size)},f.name))
      ]}):null,
      detail.sidecars.length?jsxs('div',{className:'flex flex-col gap-2 text-xs',children:[
        jsx('span',{className:'font-medium',children:'Optional companion files (vision or speculative drafter)'}),
        ...detail.sidecars.map(v=>jsxs('label',{className:'flex gap-2 items-start',children:[
          jsx('input',{type:'checkbox',checked:sidecars.includes(v.id),disabled:busy,onChange:e=>setSidecars(old=>e.target.checked?[...old,v.id]:old.filter(id=>id!==v.id))}),
          jsx('span',{className:'break-all',children:v.label+' - '+bytes(v.size)})
        ]},v.id))
      ]}):null,
      detail.required.length?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:detail.required.length+' tokenizer/config files included automatically.'}):provider==='strata'?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'No tokenizer/config files listed here. Some Strata packs require a separate official tokenizer.'}):null,
      selected?jsxs('div',{className:'flex flex-col gap-1 text-xs',children:[
        jsx('span',{className:'font-medium',children:'Total selected: '+bytes(total)}),
        jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:'Destination: '+(destination||'Loading settings...')}),
        jsx('span',{className:'text-(--ui-text-tertiary)',children:'One download at a time, capped at 55 MiB/s. An existing different file is never overwritten.'}),
        jsx('div',{children:btn('Download Selected Model',()=>action('download'),active||busy||!destination||total==null||loading)})
      ]}):null
    ]}):null,
    error?jsx('p',{role:'alert',className:'text-xs text-red-500',children:error}):null
  ]})
}


function LocalModels({provider}) {
  const [data,setData]=useState(null)
  const [loading,setLoading]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [showLink,setShowLink]=useState(false)
  const [folder,setFolder]=useState('')
  const [newFor,setNewFor]=useState('')
  const [configName,setConfigName]=useState('')
  const [editingDisplay,setEditingDisplay]=useState('')
  const [displayName,setDisplayName]=useState('')
  const [expanded,setExpanded]=useState({})
  const inputClass='w-full rounded border border-(--ui-stroke-secondary) bg-(--background) px-3 py-2 text-sm text-foreground'
  const btn=(label,onClick,disabled=false,style)=>jsx('button',{type:'button',className:'rounded border border-(--ui-stroke-secondary) px-3 py-2 text-xs hover:bg-(--chrome-action-hover) disabled:opacity-50',onClick,disabled,style,children:label})
  const gb=n=>(n/1073741824).toFixed(2)+' GiB'
  async function scan(sync=false){
    setLoading(true);setError('');setNotice('')
    try{
      const res=await rest('/models/library?provider='+encodeURIComponent(provider))
      if(!Array.isArray(res?.models))throw new Error(res?.detail||'Unable to scan local models. Restart Hermes and try again.')
      setData(res)
      if(sync){
        const report=await rest('/providers/sync',{method:'POST',body:{}})
        const issue=providerSyncMessage(report,provider)
        if(issue)setError(issue)
        else if(!report?.[provider])setError('Provider refresh did not return a result.')
        else setNotice('Models scanned and chat providers refreshed.')
        await refreshProviderMenu()
      }
    }catch(e){setError(e?.message||String(e))}
    finally{setLoading(false)}
  }
  useEffect(()=>{
    let stopped=false,timer,lastCompleted
    scan()
    async function watchDownloads(){
      try{
        const job=await rest('/models/download-status')
        if(!stopped&&job?.state==='complete'&&job.provider===provider){
          const key=[job.repo,job.target,job.label,job.total].join('|')
          if(lastCompleted!==key){lastCompleted=key;scan(true)}
        }
      }catch(e){ /* Scan Models remains available if status polling fails. */ }
      finally{if(!stopped)timer=setTimeout(watchDownloads,3500)}
    }
    watchDownloads()
    return()=>{stopped=true;clearTimeout(timer)}
  },[])
  async function operate(action,body){
    if(busy||loading)return
    setBusy(true);setError('');setNotice('')
    try{
      const res=await rest('/models/'+action,{method:'POST',body})
      if(Array.isArray(res?.models)){
        setData(res)
        await refreshProviderMenu()
        if(action==='link-folder'){setFolder('');setShowLink(false);setNotice('Model folder linked. No files moved.')}
        if(action==='unlink-folder')setNotice('Folder unlinked. Files were not deleted.')
        if(action==='config-display-name'){setEditingDisplay('');setDisplayName('');setNotice('Display name saved and chat selector refreshed.')}
        if(action==='config-create'){setNewFor('');setConfigName('');setNotice('Config created.')}
        const issue=providerSyncMessage(res.provider_sync,provider)
        if(issue)setError(issue)
      } else if(res?.opened){setNotice('Opened '+res.path)}
      else throw new Error(res?.detail||'Model library operation failed.')
    }catch(e){setError(e?.message||String(e))}
    finally{setBusy(false)}
  }
  const locked=busy||loading
  return jsxs('div',{className:'flex flex-col gap-3 rounded-md border border-(--ui-stroke-secondary) p-3',children:[
    jsxs('div',{className:'flex flex-wrap items-center justify-between gap-2',children:[
      jsx('h4',{className:'font-medium',children:'Models'+(data?' ('+data.models.length+')':'')}),
      jsxs('div',{className:'flex flex-wrap gap-2',children:[
        btn(loading?'Scanning...':'Scan Models',()=>scan(true),locked),
        btn('Link Model Folder',()=>setShowLink(v=>!v),locked),
        btn('Open Configs Folder',()=>operate('config-folder',{}),locked)
      ]})
    ]}),
    data?jsx('p',{className:'text-xs break-all text-(--ui-text-tertiary)',children:'Scan folder: '+data.folder}):null,
    showLink?jsxs('div',{className:'flex flex-col gap-2 rounded border border-(--ui-stroke-secondary) p-2',children:[
      jsx('label',{htmlFor:'aio-link-folder-'+provider,className:'text-xs font-medium',children:'Existing model folder (outside the configured download folder)'}),
      jsx('input',{id:'aio-link-folder-'+provider,className:inputClass,value:folder,placeholder:'C:\\Models',disabled:locked,onChange:e=>setFolder(e.target.value)}),
      jsxs('div',{className:'flex gap-2',children:[btn('Link Folder',()=>operate('link-folder',{provider,folder}),locked||!folder.trim()),btn('Cancel',()=>setShowLink(false),locked)]}),
      jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Links only the location; no copies or moves are made.'})
    ]}):null,
    data?.linked_folders?.length?jsxs('div',{className:'flex flex-col gap-1 text-xs',children:[
      jsx('span',{className:'font-medium',children:'Linked folders'}),
      ...data.linked_folders.map(path=>jsxs('div',{className:'flex items-center justify-between gap-2',children:[
        jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:path}),btn('Unlink',()=>operate('unlink-folder',{provider,folder:path}),locked)
      ]},path))
    ]}):null,
    data?.warnings?.length?jsx('div',{className:'text-xs flex flex-col gap-1',style:{color:amber},children:data.warnings.map(w=>jsx('span',{children:w},w))}):null,
    data?.models?.length?jsx('div',{className:'flex flex-col gap-3',children:data.models.map(model=>jsxs('article',{className:'flex flex-col gap-2 rounded border border-(--ui-stroke-secondary) p-3',children:[
      jsxs('div',{className:'flex flex-wrap items-start justify-between gap-2',children:[
        jsx('h5',{className:'font-medium break-all',children:model.name}),
        jsx('span',{className:'text-xs rounded px-2 py-1',style:{color:green,backgroundColor:'rgba(34,197,94,.12)'},children:model.source==='downloaded'?'Downloaded via AIO':'Detected locally'})
      ]}),
      jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:gb(model.size)+' - '+model.files.length+' model file'+(model.files.length===1?'':'s')+' - '+({'llama-cpp':'GGUF',strata:'STRATA',basalt:'BASALT'}[provider])}),
      jsx('p',{className:'text-xs break-all text-(--ui-text-tertiary)',children:model.path}),
      provider==='strata'&&!model.path.split(/[\\/]/).pop().toLowerCase().includes('nemochonk')?jsx('p',{className:'text-xs',style:{color:amber},children:'Download-only: the currently verified Strata adapter supports NemoChonk Nano.'}):null,
      model.repo?jsx('p',{className:'text-xs break-all text-(--ui-text-tertiary)',children:'Hugging Face: '+model.repo}):null,
      model.files.length>1?jsx('div',{children:btn(expanded[model.id]?'Hide Model Files':'Show Model Files',()=>setExpanded(old=>({...old,[model.id]:!old[model.id]})),false)}):null,
      expanded[model.id]?jsx('div',{className:'flex flex-col gap-1 text-xs text-(--ui-text-tertiary)',children:model.files.map(f=>jsx('span',{className:'break-all',children:f},f))}):null,
      jsxs('div',{className:'flex flex-col gap-2 border-t border-(--ui-stroke-secondary) pt-2',children:[
        jsxs('div',{className:'flex items-center justify-between flex-wrap gap-2',children:[
          jsx('span',{className:'text-xs font-medium',children:'Configurations ('+model.configs.length+')'}),
          jsxs('div',{className:'flex flex-wrap gap-2',children:[
            btn('New Config',()=>{setNewFor(model.id);setConfigName('');setNotice('')},locked||(provider==='strata'&&!model.path.split(/[\\/]/).pop().toLowerCase().includes('nemochonk'))),
            btn('Open Config Folder',()=>operate('config-folder',{provider,model_id:model.id}),locked)
          ]})
        ]}),
        newFor===model.id?jsxs('div',{className:'flex flex-wrap gap-2 items-center',children:[
          jsx('p',{className:'w-full text-xs text-(--ui-text-tertiary)',children:provider==='strata'?'Creates a 64K text-only Nano starter using the existing validated memory budget. Adjust the JSON for your hardware; Hermes 1.0.8 requires at least 64,000 tokens.':'Creates a 64K text-only starter with editable memory and offload settings. Hermes 1.0.8 requires at least 64,000 tokens.'}),
          jsx('input',{className:inputClass,id:'aio-config-name-'+model.id,'aria-label':'Config name',value:configName,placeholder:'e.g. Gaming, Long Context, Maximum Offload',disabled:locked,onChange:e=>setConfigName(e.target.value),onKeyDown:e=>{if(e.key==='Enter'&&configName.trim())operate('config-create',{provider,model_id:model.id,name:configName})}}),
          btn('Create Config',()=>operate('config-create',{provider,model_id:model.id,name:configName}),locked||!configName.trim()),
          btn('Cancel',()=>{setNewFor('');setConfigName('')},locked)
        ]}):null,
        model.configs.length?jsx('div',{className:'flex flex-col gap-1',children:model.configs.map(config=>jsxs('div',{className:'flex flex-wrap items-center justify-between gap-2 rounded border border-(--ui-stroke-secondary) p-2 text-xs',children:[
          jsxs('div',{className:'flex flex-col gap-1',children:[
            jsx('span',{className:'font-medium break-all',children:config.name}),
            config.display_name?jsx('span',{className:'break-all text-(--ui-text-secondary)',children:'Display name: '+config.display_name}):null,
            !config.valid?jsx('span',{style:{color:amber},children:config.error||'Invalid JSON or model reference. Open to repair.'}):null,
            jsx('span',{className:'break-all text-(--ui-text-tertiary)',children:config.file})
          ]}),
          jsxs('div',{className:'flex flex-wrap gap-2',children:[
            btn('Edit Display Name',()=>{setEditingDisplay(model.id+'/'+config.file);setDisplayName(config.display_name||'')},locked||!config.valid),
            btn('Open JSON',()=>operate('config-open',{provider,model_id:model.id,file:config.file}),locked)
          ]}),
          editingDisplay===model.id+'/'+config.file?jsxs('div',{className:'w-full flex flex-col gap-2',children:[
            jsx('input',{className:inputClass,'aria-label':'Model selector display name',maxLength:80,value:displayName,placeholder:'Prefer hyphens over spaces; blank restores original',disabled:locked,onChange:e=>setDisplayName(e.target.value),onKeyDown:e=>{if(e.key==='Enter')operate('config-display-name',{provider,model_id:model.id,file:config.file,display_name:displayName})}}),
            jsxs('div',{className:'flex gap-2',children:[btn('Save Display Name',()=>operate('config-display-name',{provider,model_id:model.id,file:config.file,display_name:displayName}),locked),btn('Cancel',()=>setEditingDisplay(''),locked)]})
          ]}):null
        ]},config.file))}):jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'No configurations yet.'}),
        jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'Configs are listed under the installed engine’s AIO provider. Open JSON to edit runtime options; Scan Models refreshes the chat selector.'})
      ]})
    ]},model.id))}):data?jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'No complete compatible model files found. Download a model in Model Hub or link an existing folder.'}):!error?jsx('p',{role:'status',className:'text-xs text-(--ui-text-tertiary)',children:'Scanning local models...'}):null,
    notice?jsx('p',{role:'status',className:'text-xs break-all',style:{color:green},children:notice}):null,
    error?jsx('p',{role:'alert',className:'text-xs text-red-500',children:error}):null
  ]})
}


function RuntimeSettings({provider}) {
  const [data,setData]=useState(null)
  const [minutes,setMinutes]=useState(null)
  const [pending,setPending]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [dirty,setDirty]=useState(false)
  async function read(){
    const result=await rest('/'+provider+'/runtime-settings')
    if(typeof result?.idle_unload_minutes!=='number')throw new Error(result?.detail||'Runtime settings unavailable.')
    return result
  }
  useEffect(()=>{
    let stopped=false,timer
    async function poll(){
      try{const res=await read();if(!stopped){setData(res);setMinutes(old=>old===null?String(res.idle_unload_minutes):old)}}
      catch(e){if(!stopped)setError(e?.message||String(e))}
      finally{if(!stopped)timer=setTimeout(poll,3000)}
    }
    poll();return()=>{stopped=true;clearTimeout(timer)}
  },[])
  async function act(action){
    if(pending)return
    setPending(true);setError('');setNotice('')
    try {
      const res=await rest('/'+provider+'/'+action,{method:'POST',body:action==='runtime-settings'?{idle_unload_minutes:Number(minutes)}:{}})
      if(res?.detail||(res?.error && res?.state!=='unloaded'))throw new Error(res.detail||res.error)
      if(action==='runtime-settings'){if(typeof res?.idle_unload_minutes!=='number')throw new Error('Could not save runtime settings');setData(res);setDirty(false);setNotice('Saved.')}
      else {if(res?.state!=='unloaded')throw new Error('Runtime did not report unloaded.');setData(old=>({...old,runtime:res}));setNotice('Model unloaded.')}
    }catch(e){setError(e?.message||String(e))}
    finally{setPending(false)}
  }
  const btn=(label,onClick,disabled)=>jsx('button',{type:'button',className:'rounded border border-(--ui-stroke-secondary) px-3 py-2 text-xs hover:bg-(--chrome-action-hover) disabled:opacity-50',onClick,disabled,children:label})
  const state=data?.runtime?.state
  return jsxs('div',{className:'rounded-md border border-(--ui-stroke-secondary) p-3 flex flex-col gap-2',children:[
    jsx('h4',{className:'font-semibold',children:'Runtime Settings'}),
    jsx('p',{className:'text-xs',style:{color:state==='ready'?green:undefined},children:!data?'Reading runtime settings...':state==='ready'?'Model loaded':state==='starting'?'Loading model':'No model loaded'}),
    jsxs('div',{className:'flex flex-wrap gap-2 items-center',children:[
      jsx('label',{htmlFor:'aio-idle-'+provider,children:'Unload after idle (minutes)'}),
      jsx('input',{id:'aio-idle-'+provider,type:'number',min:0,max:10080,step:1,value:minutes??'',className:'w-24 rounded border border-(--ui-stroke-secondary) bg-(--background) p-2',onChange:e=>{setMinutes(e.target.value);setDirty(true)}}),
      btn('Save',()=>act('runtime-settings'),!data||pending||!dirty||minutes===''||!Number.isInteger(Number(minutes))||Number(minutes)<0||Number(minutes)>10080),
      btn('Unload Now',()=>act('unload'),!data?.installed||pending||data?.runtime?.busy>0||state==='unloaded')
    ]}),
    jsx('p',{className:'text-xs text-(--ui-text-tertiary)',children:'15 minutes by default; 0 disables automatic unloading. Time starts after the last request completes. The runtime loads again on the next chat request.'}),
    data?.runtime?.error?jsx('p',{className:'text-xs text-amber-500',children:data.runtime.error}):null,
    notice?jsx('p',{role:'status',style:{color:green},children:notice}):null,
    error?jsx('p',{role:'alert',className:'text-xs text-red-500',children:error}):null
  ]})
}

function Page() {
  const [selected, setSelected] = useState(providers[0].id)
  const provider = tabs.find(item => item.id === selected) || tabs[0]
  const [platform, setPlatform] = useState(null)
  const [platformError, setPlatformError] = useState('')
  useEffect(() => {
    let cancelled = false
    Promise.resolve().then(() => rest('/runtime/platform')).then(result => {
      if (!cancelled) setPlatform(result)
    }).catch(() => {
      if (!cancelled) setPlatformError('Unable to detect the Hermes host platform.')
    })
    return () => { cancelled = true }
  }, [])
  return jsxs('div', {
    className: 'flex h-full flex-col gap-4 overflow-y-auto p-5 text-sm',
    children: [
      jsx('h2', { className: 'text-lg font-semibold', children: 'Local AIO' }),
      jsx('p', { className: 'text-xs text-(--ui-text-tertiary)', children: 'Local inference providers' }),
      jsx('div', { role: 'tablist', 'aria-label': 'Local AIO tabs',
        className: 'flex flex-wrap gap-1 border-b border-(--ui-stroke-secondary)',
        children: tabs.map((item, index) => jsx('button', {
          type: 'button', role: 'tab', id: 'aio-tab-' + item.id,
          'aria-selected': selected === item.id,
          'aria-controls': 'aio-panel-' + item.id,
          tabIndex: selected === item.id ? 0 : -1,
          className: 'rounded-t-md border-b-2 px-4 py-2 font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 ' +
            (selected === item.id ? 'border-(--ui-text-primary) bg-(--chrome-action-hover) text-(--ui-text-primary)' : 'border-transparent text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover)'),
          style: selected === item.id ? { borderBottomColor: 'var(--ui-text-primary, currentColor)', backgroundColor: 'var(--chrome-action-hover, rgba(128,128,128,.15))', fontWeight: 700 } : undefined,
          onClick: () => setSelected(item.id),
          onKeyDown: event => {
            let next
            if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
            else if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length
            else if (event.key === 'Home') next = 0
            else if (event.key === 'End') next = tabs.length - 1
            else return
            event.preventDefault()
            setSelected(tabs[next].id)
            event.currentTarget.parentElement?.querySelectorAll('[role="tab"]')[next]?.focus()
          },
          children: item.label
        }, item.id))
      }),
      jsxs('section', { role: 'tabpanel', id: 'aio-panel-' + provider.id,
        'aria-labelledby': 'aio-tab-' + provider.id,
        className: 'flex flex-col gap-3 rounded-lg border border-(--ui-stroke-secondary) p-4',
        children: [
          jsx('h3', { className: 'text-base font-medium', children: provider.label }),
          selected==='settings'? (platform?.supported?jsx(StorageSettings,{}):jsx('p',{children:platformError||(platform?platform.message:'Checking Hermes host platform.')})) : selected==='model-hub'?jsx(ModelHub,{}):jsxs('div', { className: 'flex flex-col gap-2 rounded-md border border-(--ui-stroke-secondary) p-3', children: [
            
            jsx('p', { role: 'status', className: 'text-xs ' + (platform && !platform.supported ? 'text-amber-500' : 'text-(--ui-text-tertiary)'), children: platformError || (platform ? (platform.supported ? 'Windows host detected.' : platform.message) : 'Checking Hermes host platform…') }),
            platform?.supported ? jsx(Runtime,{provider:provider.id},provider.id) : null,
            platform?.supported ? jsx(RuntimeSettings,{provider:provider.id},provider.id+'-runtime-settings') : null,
            platform?.supported ? jsx(LocalModels,{provider:provider.id},provider.id+'-models') : null
          ] })
        ]
      })
    ]
  })
}

export default { id: ID, name: 'Local AIO', register(ctx) {
  rest = (path, opts) => ctx.rest(path, opts)
  ctx.registerMany([
    { id: 'page', area: ROUTES_AREA, data: { path: '/local-aio' }, render: () => jsx(Page, {}) },
    { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: '/local-aio', label: 'Local AIO', codicon: 'server' } }
  ])
}}


