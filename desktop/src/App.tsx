import { useEffect, useState, type ReactNode } from 'react';
import { Activity, BarChart3, Bell, BookOpen, Check, ChevronRight, CircleHelp, Clock3, ExternalLink, FileText, Globe2, LayoutDashboard, Moon, Pause, Play, RefreshCw, Search, Settings2, SlidersHorizontal, Sparkles, Sun, X } from 'lucide-react';
import { listen } from '@tauri-apps/api/event';
import { openUrl } from '@tauri-apps/plugin-opener';
import { command, type Article, type NewsResponse, type State, type Status } from './api';
import FullArticleAnalysis from './ArticleAnalysis';
import BenchmarkDashboard from './BenchmarkDashboard';
import ByokSettings from './ByokSettings';

type Page = 'overview'|'news'|'sources'|'benchmarks'|'ai'|'notifications'|'settings';
const NAV: {id:Page; label:string; icon:typeof Activity}[] = [
  {id:'overview',label:'总览',icon:LayoutDashboard},{id:'news',label:'新闻',icon:BookOpen},{id:'sources',label:'信息源',icon:Globe2},
  {id:'benchmarks',label:'基准评测',icon:BarChart3},{id:'ai',label:'AI 设置',icon:Sparkles},{id:'notifications',label:'通知',icon:Bell},{id:'settings',label:'设置',icon:Settings2}];
const CATEGORY: Record<string,string> = {research:'研究进展',model_release:'模型发布',api_update:'API 更新',product_update:'产品更新',company_news:'公司动态'};
const dateText = (value?:string|null) => value ? new Date(value).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}) : '尚无记录';
const DEMO: State = {
  status:{monitoring:true,last_refresh:new Date().toISOString(),next_refresh:new Date(Date.now()+3600000).toISOString(),last_result:{feeds_ok:4,feeds_failed:0,articles_added:3,notified:2},article_count:128,new_count:3,source_status:{},data_dir:'%LOCALAPPDATA%\\AI News Desktop',usage:{requests_today:4,articles_today:9,estimated_cost_month_usd:0}},
  config:{sources:['OpenAI','Anthropic','DeepSeek','Google DeepMind'].map((organization,i)=>({name:organization+' News',organization,url:'https://example.com/'+i,enabled:true,type:'rss',category:'company_news'})),refresh_minutes:60,max_notifications_per_cycle:3,notifications_enabled:true,home_source_quota:3,default_view:'official',default_sort:'recommended',benchmark_refresh_hours:24,notifications:{categories:['model_release','research','api_update','product_update'],exclude_keywords:[],sources:[],research:false},llm:{mode:'free',provider:'openrouter',model:'openrouter/free',has_api_key:true,max_articles_per_day:20,max_requests_per_day:30,monthly_budget_usd:null},news_filter:{min_importance_score:65,min_relevance_score:60,language:'zh-CN'},preferences:{theme:'dark',language:'zh-CN',start_minimized:false,minimize_to_tray:true,quiet_start:'23:00',quiet_end:'08:00',daily_digest:false,start_at_login:false}},
  articles:[
    {id:'a',title:'Introducing the next generation of AI reasoning models',summary:'新一代推理模型提升复杂任务表现，并带来更高效的工具调用能力。',organization:'OpenAI',category:'model_release',canonical_url:'https://openai.com/news/',published_at:new Date().toISOString(),read_at:null},
    {id:'b',title:'Claude advances in scientific discovery',summary:'Anthropic 发布最新研究，探索 AI 在科学发现中的实际应用。',organization:'Anthropic',category:'research',canonical_url:'https://www.anthropic.com/news',published_at:new Date(Date.now()-3600000).toISOString(),read_at:null},
    {id:'c',title:'DeepSeek API platform update',summary:'DeepSeek 更新开发者平台，改善模型调用体验与文档。',organization:'DeepSeek',category:'api_update',canonical_url:'https://www.deepseek.com/en/news/',published_at:new Date(Date.now()-7200000).toISOString(),read_at:null},
    {id:'d',title:'Gemini research highlights',summary:'Google DeepMind 分享 Gemini 在研究任务中的新进展。',organization:'Google DeepMind',category:'research',canonical_url:'https://deepmind.google/blog/',published_at:new Date(Date.now()-86400000).toISOString(),read_at:'read'},
  ].map(a=>({...a,source:a.organization,first_seen_at:a.published_at,updated_at:null,fetched_at:a.published_at,status:'pending'}))
};

function Toggle({checked,onChange,disabled=false}:{checked:boolean;onChange:(v:boolean)=>void;disabled?:boolean}){return <button type="button" role="switch" aria-checked={checked} className={'toggle '+(checked?'on':'')} disabled={disabled} onClick={()=>onChange(!checked)}><span /></button>}
function Section({title,aside,children}:{title:string;aside?:ReactNode;children:ReactNode}){return <section className="section"><div className="section-head"><h2>{title}</h2>{aside}</div>{children}</section>}
function Pill({children,tone='neutral'}:{children:ReactNode;tone?:'neutral'|'green'|'amber'|'blue'}){return <span className={'pill '+tone}>{children}</span>}

export default function App(){
  const preview = !('__TAURI_INTERNALS__' in window);
  const [state,setState]=useState<State|null>(preview?DEMO:null);
  const [page,setPage]=useState<Page>('overview');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [search,setSearch]=useState('');
  const [org,setOrg]=useState('all');
  const [category,setCategory]=useState('all');
  const [view,setView]=useState('official');
  const [sort,setSort]=useState('recommended');
  const [newsPage,setNewsPage]=useState(0);
  const [news,setNews]=useState<NewsResponse>({items:[],total:0,organizations:[]});
  const [newsLoading,setNewsLoading]=useState(false);
  const [newsRevision,setNewsRevision]=useState(0);
  const [selected,setSelected]=useState<Article|null>(null);
  const [apiKey,setApiKey]=useState('');
  const [editingByok,setEditingByok]=useState(false);
  const [sourceName,setSourceName]=useState('');
  const [sourceUrl,setSourceUrl]=useState('');
  const [connectionMessage,setConnectionMessage]=useState('');
  const [theme,setTheme]=useState('dark');
  async function reload(){if(preview)return;try{setState(await command<State>('get_state'));setNewsRevision(v=>v+1);setError('')}catch(e){setError(String(e))}}
  useEffect(() => {
    if (preview) return;
    void reload();
    const timer = setInterval(() => void reload(), 30000);
    const unlisten = listen<string>('navigate', event => setPage(event.payload as Page));
    return () => {clearInterval(timer); void unlisten.then(stop => stop())};
  }, []);
  const refreshStatus = state?.status.refresh_state;
  const articleCount = state?.status.article_count;
  useEffect(() => {
    if (preview || refreshStatus !== 'running') return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await command<Status>('get_status');
        if (!active) return;
        if (next.refresh_state !== 'running' || next.article_count !== articleCount) {
          await reload();
          if (active) timer = setTimeout(poll, 1000);
        } else {
          timer = setTimeout(poll, 1000);
        }
      } catch {
        if (active) await reload();
        if (active) timer = setTimeout(poll, 1500);
      }
    }
    timer = setTimeout(poll, 800);
    return () => {active = false; clearTimeout(timer)};
  }, [refreshStatus, articleCount, preview]);
  useEffect(()=>{setTheme(state?.config.preferences.theme||'dark')},[state?.config.preferences.theme]);
  useEffect(()=>{if(state?.config){setView(state.config.default_view);setSort(state.config.default_sort)}},[state?.config.default_view,state?.config.default_sort]);
  useEffect(()=>{document.documentElement.dataset.theme=theme==='system'?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):theme},[theme]);
  useEffect(()=>{if(page!=='news')return;let cancelled=false;const timer=setTimeout(()=>{if(preview){const items=DEMO.articles.filter(a=>(view==='history'||(view==='official'?!a.source.toLowerCase().startsWith('arxiv'):a.source.toLowerCase().startsWith('arxiv')))&&(org==='all'||a.organization===org)&&(category==='all'||a.category===category)&&(`${a.title} ${a.summary} ${a.organization}`.toLowerCase().includes(search.toLowerCase()))).sort((a,b)=>sort==='oldest'?a.published_at.localeCompare(b.published_at):b.published_at.localeCompare(a.published_at));setNews({items:items.slice(newsPage*100,(newsPage+1)*100),total:items.length,organizations:[...new Set(DEMO.articles.map(a=>a.organization))]});return}setNewsLoading(true);void command<NewsResponse>('get_news',{search,organization:org,category,sort,view,limit:100,offset:newsPage*100}).then(result=>{if(!cancelled){setNews(result);setError('')}}).catch(e=>{if(!cancelled)setError(String(e))}).finally(()=>{if(!cancelled)setNewsLoading(false)})},search?250:0);return()=>{cancelled=true;clearTimeout(timer)}},[page,search,org,category,sort,view,newsPage,newsRevision,preview]);
  async function act(method:string,params:Record<string,unknown>={}){if(preview){setError('预览模式：请在桌面应用中使用此操作');return false}setBusy(true);setError('');try{await command(method,params);await reload();return true}catch(e){setError(String(e));return false}finally{setBusy(false)}}
  async function saveConfig(patch:Record<string,unknown>){return act('save_config',{patch})}
  async function testConnection(){setConnectionMessage('正在测试…');try{await command('test_connection');setConnectionMessage('连接成功')}catch(e){setConnectionMessage(`连接失败：${String(e)}`)}}
  async function savePrefs(patch:Record<string,unknown>){if('theme' in patch)setTheme(String(patch.theme));await act('save_preferences',{patch})}
  const articles=state?.articles||[];
  const config=state?.config; const status=state?.status;
  const showByok = editingByok || config?.llm.mode === 'byok';
  return <div className="app-shell"><aside className="sidebar"><div className="brand"><div className="brand-icon"><Sparkles size={19}/></div><div><strong>AI News</strong><small>DESKTOP AGENT</small></div></div><div className="nav-caption">工作空间</div><nav>{NAV.map(({id,label,icon:Icon})=><button key={id} className={'nav-item '+(page===id?'active':'')} onClick={()=>setPage(id)}><Icon size={18} strokeWidth={1.8}/><span>{label}</span>{id==='news'&&!!status?.new_count&&<em>{status.new_count}</em>}</button>)}</nav><div className="sidebar-bottom"><div className="service-state"><span className={'status-dot '+(status?.monitoring?'live':'')}/><div><strong>{status?.monitoring?'正在监控':'监控已暂停'}</strong><small>{status?.monitoring?'后台持续运行':'可以随时恢复'}</small></div></div><div className="sidebar-version">AI News Desktop <span>v0.5.0</span></div></div></aside>
    <main className="main"><header className="topbar"><div className="breadcrumb">工作空间 <ChevronRight size={14}/> <strong>{NAV.find(n=>n.id===page)?.label}</strong></div><div className="top-actions"><span className="top-time"><Clock3 size={14}/> 下次更新 {dateText(status?.next_refresh)}</span><button className="icon-button" title="刷新状态" onClick={()=>void reload()}><RefreshCw size={17}/></button></div></header>
    <div className="content">{error&&<div className="error-banner"><CircleHelp size={16}/>{error}<button onClick={()=>setError('')}><X size={15}/></button></div>}{!state?<div className="empty" role="status">{error?'新闻服务暂时不可用。请重试。':'正在初始化 AI News…'}{error&&<div><button className="secondary" onClick={()=>void reload()}>重试连接</button></div>}</div>:<>
      {refreshStatus==='running' && <div className="refresh-banner" role="status"><RefreshCw size={15}/> {status?.initial_fetch?'正在获取初始新闻…':'正在更新新闻…'}</div>}
      {status?.refresh_error && <div className="error-banner" role="status"><CircleHelp size={16}/>{status.refresh_error}<button onClick={()=>void act('refresh')}>重试</button></div>}
      {page==='overview'&&<><div className="page-title"><div><div className="eyebrow">GOOD TO SEE YOU</div><h1>新闻总览</h1><p>关注重要的 AI 进展，保持信息清晰有序。</p></div><button className="primary" disabled={busy||refreshStatus==='running'} onClick={()=>void act('refresh')}><RefreshCw size={16}/> 立即更新</button></div><div className="hero-status"><div className="hero-symbol"><Activity size={22}/></div><div className="hero-text"><div><h2>{status?.monitoring?'正在监控 AI 动态':'监控已暂停'}</h2><Pill tone={status?.monitoring?'green':'amber'}>{status?.monitoring?'运行中':'已暂停'}</Pill></div><p>上次更新：{dateText(status?.last_refresh)} <span className="bullet">·</span> 下次更新：{dateText(status?.next_refresh)}</p></div><button className="secondary" disabled={busy} onClick={()=>void act('set_monitoring',{enabled:!status?.monitoring})}>{status?.monitoring?<Pause size={15}/>:<Play size={15}/>} {status?.monitoring?'暂停监控':'开始监控'}</button></div><div className="metric-row"><div className="metric"><span>待关注新闻</span><strong>{status?.new_count||0}</strong><small>数据库共 {status?.article_count||0} 篇</small></div><div className="metric"><span>本次新增</span><strong>{status?.last_result?.articles_added??'—'}</strong><small>成功抓取 {status?.last_result?.feeds_ok??0} 个信息源</small></div><div className="metric"><span>AI 分析模式</span><strong className="metric-word">{config?.llm.mode==='disabled'?'已关闭':config?.llm.mode==='free'?'免费 API':'自带密钥'}</strong><small>{config?.llm.provider} · {status?.usage.articles_today||0} 篇 / 今日</small></div></div><div className="two-col"><Section title="重要新闻" aside={<button className="text-button" onClick={()=>setPage('news')}>查看全部 <ChevronRight size={15}/></button>}>{articles.length?<div className="news-mini-list">{articles.slice(0,4).map(a=><button key={a.id} onClick={()=>{setSelected(a);setPage('news')}}><span className="mini-source">{a.organization}</span><span className="mini-title">{a.title}</span><span className="mini-date">{dateText(a.published_at)}</span><ChevronRight size={15}/></button>)}</div>:<div className="empty-inline">{refreshStatus==='running'?'等待信息源响应。':'还没有新闻。可点击「立即更新」抓取。'}</div>}</Section><Section title="最近活动"><div className="activity-list"><div><span className="activity-icon green"><Check size={15}/></span><div><strong>{status?.last_result?`已抓取 ${status.last_result.feeds_ok} 个信息源`:'等待首次抓取'}</strong><small>{dateText(status?.last_refresh)}</small></div></div><div><span className="activity-icon blue"><Bell size={15}/></span><div><strong>{status?.last_result?`已发送 ${status.last_result.notified} 条通知`:'通知服务已就绪'}</strong><small>Windows 原生通知</small></div></div><div><span className="activity-icon purple"><Sparkles size={15}/></span><div><strong>{config?.llm.mode==='disabled'?'AI 分析已关闭':'AI 分析已启用'}</strong><small>{config?.llm.provider} · {config?.llm.model}</small></div></div></div></Section></div></>}
      {page==='news'&&<>
        <div className="page-title"><div><div className="eyebrow">YOUR FEED</div><h1>新闻</h1><p>浏览、筛选和管理已收集的 AI 新闻。</p></div><Pill tone="blue">{news.total} 篇新闻</Pill></div>
        <div className="segmented feed-views">{[{id:'official',label:'官方动态'},{id:'research',label:'研究论文'},{id:'history',label:'全部历史'}].map(item=><button key={item.id} className={view===item.id?'active':''} onClick={()=>{setView(item.id);setNewsPage(0)}}>{item.label}</button>)}</div>
        <div className="toolbar">
          <label className="search"><Search size={16}/><input value={search} onChange={e=>{setSearch(e.target.value);setNewsPage(0)}} placeholder="搜索标题、摘要或机构"/></label>
          <select value={org} onChange={e=>{setOrg(e.target.value);setNewsPage(0)}}><option value="all">所有机构</option>{news.organizations.map(x=><option key={x} value={x}>{x}</option>)}</select>
          <select value={category} onChange={e=>{setCategory(e.target.value);setNewsPage(0)}}><option value="all">所有分类</option>{Object.entries(CATEGORY).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
          <select value={sort} onChange={e=>{setSort(e.target.value);setNewsPage(0)}}><option value="recommended">推荐排序</option><option value="newest">最新优先</option><option value="oldest">最早优先</option></select>
        </div>
        <div className="feed-list">{newsLoading&&news.items.length===0?<div className="empty-inline">正在加载新闻…</div>:news.items.length?news.items.map(a=><button key={a.id} className={'feed-item '+(a.read_at?'read':'')} onClick={()=>setSelected(a)}><span className="unread-dot"/><div className="feed-body"><div className="feed-meta"><strong>{a.organization}</strong><span>{CATEGORY[a.category]||a.category}</span><span>{dateText(a.published_at)}</span></div><h3>{a.title}</h3><p>{a.chinese_summary||a.summary}</p></div>{a.importance_score!==undefined&&<Pill tone="blue">{a.importance_score} 分</Pill>}<ChevronRight size={17}/></button>):<div className="empty-inline">{status?.initial_fetch&&refreshStatus==='running'?'等待首批新闻。':'没有符合条件的新闻。'}</div>}</div>
        {news.total>100&&<div className="pagination"><span>第 {newsPage*100+1}–{Math.min((newsPage+1)*100,news.total)} 篇，共 {news.total} 篇</span><div><button className="secondary" disabled={newsLoading||newsPage===0} onClick={()=>setNewsPage(v=>v-1)}>上一页</button><button className="secondary" disabled={newsLoading||(newsPage+1)*100>=news.total} onClick={()=>setNewsPage(v=>v+1)}>下一页</button></div></div>}
      </>}
      {page==='sources'&&<><div className="page-title"><div><div className="eyebrow">MONITORED CHANNELS</div><h1>信息源</h1><p>控制各机构新闻源和抓取频率。</p></div><button className="secondary" disabled={busy||refreshStatus==='running'} onClick={()=>void act('refresh')}><RefreshCw size={15}/> 全部更新</button></div><Section title="已配置来源" aside={<Pill>{config?.sources.length} 个来源</Pill>}><div className="source-list">{config?.sources.map((source,i)=><div className="source-item" key={source.url}><div className="source-avatar">{source.organization.slice(0,1)}</div><div className="source-details"><strong>{source.organization}</strong><small>{source.name} · {source.type.toUpperCase()}</small><span>上次尝试：{dateText(status?.source_status[source.url]?.last_attempt)} · 上次成功：{dateText(status?.source_status[source.url]?.last_success)} · {status?.source_status[source.url]?.state==='error'?`失败：${status.source_status[source.url].last_error}`:status?.source_status[source.url]?.state==='ok'?`新增 ${status.source_status[source.url].articles_added} 篇`:'尚未抓取'}</span></div><Pill tone={source.enabled?'green':'neutral'}>{source.enabled?'已启用':'已停用'}</Pill><button className="icon-button" title="单独更新" disabled={busy||refreshStatus==='running'} onClick={()=>void act('refresh',{source_url:source.url})}><RefreshCw size={15}/></button><Toggle checked={source.enabled} onChange={v=>void saveConfig({sources:config.sources.map((s,j)=>j===i?{...s,enabled:v}:s)})}/></div>)}</div></Section><Section title="添加 RSS 来源"><form className="add-source" onSubmit={e=>{e.preventDefault();if(!config||!sourceName.trim()||!/^https:\/\//.test(sourceUrl))return;void saveConfig({sources:[...config.sources,{name:sourceName.trim(),organization:sourceName.trim(),url:sourceUrl.trim(),enabled:true,type:"rss",category:"company_news",card_classes:[],card_tag:"",card_attribute:"",link_prefix:""}]});setSourceName('');setSourceUrl('')}}><input value={sourceName} onChange={e=>setSourceName(e.target.value)} placeholder="机构或来源名称" required/><input type="url" value={sourceUrl} onChange={e=>setSourceUrl(e.target.value)} placeholder="https://example.com/feed.xml" required/><button className="secondary" type="submit">添加来源</button></form></Section><Section title="更新频率"><div className="setting-row"><div><strong>自动更新间隔</strong><small>所有已启用来源按此时间间隔抓取。</small></div><select value={config?.refresh_minutes} onChange={e=>void saveConfig({refresh_minutes:Number(e.target.value)})}>{[1,2,3,6,12,24].map(n=><option key={n} value={n*60}>{n} 小时</option>)}</select></div></Section></>}
      {page==='benchmarks'&&<BenchmarkDashboard preview={preview}/>}
      {page==='ai'&&<>
        <div className="page-title">
          <div><div className="eyebrow">INTELLIGENCE</div><h1>AI 设置</h1><p>生成中文摘要，并筛选值得关注的进展。</p></div>
          <Pill tone={config?.llm.mode==='disabled'?'neutral':'blue'}>
            {config?.llm.mode==='disabled'?'已关闭':config?.llm.mode==='free'?'免费 API 已启用':'BYOK 已启用'}
          </Pill>
        </div>
        <Section title="分析模式">
          <div className="mode-grid">
            {[
              {id:'free',title:'免费 API',description:'使用支持免费额度的云端模型'},
              {id:'byok',title:'自带 API Key',description:'连接你自己的服务商账户'},
              {id:'disabled',title:'关闭 AI 分析',description:'仅使用原始新闻与规则筛选'},
            ].map(mode => <button key={mode.id} className={'mode-card '+((showByok?'byok':config?.llm.mode)===mode.id?'selected':'')}
              disabled={busy} onClick={() => {
                setApiKey('');
                setConnectionMessage('');
                if (mode.id === 'byok') setEditingByok(true);
                else if (preview && mode.id === config?.llm.mode) setEditingByok(false);
                else void saveConfig({llm:{mode:mode.id}}).then(saved => {if (saved) setEditingByok(false)});
              }}>
              <span className="radio"><span/></span><strong>{mode.title}</strong><small>{mode.description}</small>
            </button>)}
          </div>
        </Section>
        {showByok && <Section title="BYOK 连接"><ByokSettings preview={preview} onChange={reload}/></Section>}
        {!showByok && config?.llm.mode==='free' && <Section title="模型与凭据">
          <div className="form-grid">
            <label>服务商<select value={config.llm.provider} onChange={event => void saveConfig({llm:{provider:event.target.value,
              model:event.target.value==='openrouter'?'openrouter/free':config.llm.model}})}>
              {['openrouter','gemini','groq'].map(provider => <option key={provider}>{provider}</option>)}
            </select></label>
            <label>模型 ID<input defaultValue={config.llm.model} key={config.llm.model} onBlur={event => {
              if (event.target.value!==config.llm.model) void saveConfig({llm:{model:event.target.value}});
            }}/></label>
            <label className="wide">API Key <span className="muted">{config.llm.has_api_key?'已安全保存':'尚未保存'}</span>
              <div className="key-row"><input type="password" value={apiKey} onChange={event => setApiKey(event.target.value)}
                placeholder="输入新密钥以替换已保存的密钥"/>
                <button className="secondary" disabled={!apiKey||busy} onClick={() => {
                  void saveConfig({llm:{api_key:apiKey}});
                  setApiKey('');
                }}>保存密钥</button>
              </div>
            </label>
            <div className="test-connection"><button className="secondary" onClick={() => void testConnection()}>测试连接</button>
              <span>{connectionMessage}</span>
            </div>
          </div>
        </Section>}
        <Section title="用量与筛选"><div className="settings-stack"><NumberSetting title="每日请求上限" value={config?.llm.max_requests_per_day||30} onSave={v=>void saveConfig({llm:{max_requests_per_day:v}})} min={1}/><NumberSetting title="每日文章上限" value={config?.llm.max_articles_per_day||20} onSave={v=>void saveConfig({llm:{max_articles_per_day:v}})} min={1}/><NumberSetting title="重要性阈值" value={config?.news_filter.min_importance_score||65} onSave={v=>void saveConfig({news_filter:{min_importance_score:v}})} min={0} max={100}/><div className="setting-row"><div><strong>原文解读语言</strong><small>用于新闻详情中的 AI 解读。</small></div><select aria-label="原文解读语言" value={config?.news_filter.language || 'zh-CN'} onChange={event=>void saveConfig({news_filter:{language:event.target.value}})}><option value="zh-CN">简体中文</option><option value="en">English</option></select></div></div></Section></>}
      {page==='notifications'&&<><div className="page-title"><div><div className="eyebrow">STAY INFORMED</div><h1>通知</h1><p>使用 Windows 原生通知提醒重要新闻。</p></div></div><Section title="通知偏好"><div className="settings-stack"><div className="setting-row"><div><strong>启用桌面通知</strong><small>窗口隐藏时仍会发送通知。</small></div><Toggle checked={!!config?.notifications_enabled} onChange={v=>void saveConfig({notifications_enabled:v})}/></div><NumberSetting title="每次更新最多通知" value={config?.max_notifications_per_cycle||0} min={0} max={20} onSave={v=>void saveConfig({max_notifications_per_cycle:v})}/><div className="setting-row"><div><strong>通知类别</strong><small>只提醒选中的新闻类型。</small></div><div className="check-row">{Object.entries(CATEGORY).map(([k,v])=><label key={k}><input type="checkbox" checked={config?.notifications.categories.includes(k)} onChange={e=>void saveConfig({notifications:{categories:e.target.checked?[...(config?.notifications.categories||[]),k]:config?.notifications.categories.filter(x=>x!==k)}})}/>{v}</label>)}</div></div><div className="setting-row"><div><strong>安静时段</strong><small>时段内暂缓通知发送，新闻仍会保存。</small></div><div className="time-pair"><input type="time" value={config?.preferences.quiet_start} onChange={e=>void savePrefs({quiet_start:e.target.value})}/><span>至</span><input type="time" value={config?.preferences.quiet_end} onChange={e=>void savePrefs({quiet_end:e.target.value})}/></div></div></div></Section><Section title="来源提醒"><div className="settings-stack"><div className="setting-row"><div><strong>研究论文通知</strong><small>论文仍会照常收集。</small></div><Toggle checked={!!config?.notifications.research} onChange={v=>void saveConfig({notifications:{research:v}})}/></div>{config?.sources.filter(x=>x.enabled).map(source=><div className="setting-row" key={source.url}><div><strong>{source.organization}</strong><small>仅影响通知，不影响收集。</small></div><Toggle checked={!config.notifications.sources.length||config.notifications.sources.includes(source.name)} onChange={v=>{const all=config.sources.filter(x=>x.enabled).map(x=>x.name);const current=config.notifications.sources.length?config.notifications.sources:all;void saveConfig({notifications:{sources:v?[...new Set([...current.filter(x=>x!=='__none__'),source.name])]:current.filter(x=>x!==source.name).length?current.filter(x=>x!==source.name):['__none__']}})}}/></div>)}</div></Section><Section title="通知预览"><div className="toast-preview"><div className="toast-icon"><Sparkles size={17}/></div><div><strong>AI News Desktop</strong><p>OpenAI · 新模型发布</p><small>点击查看原始文章</small></div></div></Section></>}
      {page==='settings'&&<><div className="page-title"><div><div className="eyebrow">PREFERENCES</div><h1>设置</h1><p>调整桌面应用的外观和运行方式。</p></div></div><Section title="外观"><div className="setting-row"><div><strong>主题</strong><small>适应你的 Windows 工作环境。</small></div><div className="segmented">{[{id:'light',label:'浅色',icon:Sun},{id:'dark',label:'深色',icon:Moon},{id:'system',label:'跟随系统',icon:SlidersHorizontal}].map(({id,label,icon:Icon})=><button key={id} className={theme===id?'active':''} onClick={()=>void savePrefs({theme:id})}><Icon size={14}/>{label}</button>)}</div></div></Section><Section title="新闻首页"><div className="settings-stack"><div className="setting-row"><div><strong>默认视图</strong></div><select value={config?.default_view} onChange={e=>void saveConfig({default_view:e.target.value})}><option value="official">官方动态</option><option value="research">研究论文</option><option value="history">全部历史</option></select></div><div className="setting-row"><div><strong>默认排序</strong></div><select value={config?.default_sort} onChange={e=>void saveConfig({default_sort:e.target.value})}><option value="recommended">推荐排序</option><option value="newest">最新优先</option></select></div><NumberSetting title="首页每来源最多显示" value={config?.home_source_quota||3} min={1} max={20} onSave={v=>void saveConfig({home_source_quota:v})}/></div></Section><Section title="基准评测"><div className="setting-row"><div><strong>评测刷新间隔</strong><small>打开评测页时，超过此间隔的快照会自动更新。</small></div><select aria-label="评测刷新间隔" value={config?.benchmark_refresh_hours??24} onChange={event=>void saveConfig({benchmark_refresh_hours:Number(event.target.value)})}>{[...new Set([6,12,24,48,168,config?.benchmark_refresh_hours??24])].sort((a,b)=>a-b).map(hours=><option key={hours} value={hours}>{hours} 小时</option>)}</select></div></Section><Section title="启动与窗口"><div className="settings-stack"><div className="setting-row"><div><strong>关闭时最小化到托盘</strong><small>保持新闻监控在后台运行。</small></div><Toggle checked={!!config?.preferences.minimize_to_tray} onChange={v=>void savePrefs({minimize_to_tray:v})}/></div><div className="setting-row"><div><strong>启动时最小化</strong><small>应用启动后直接在后台运行。</small></div><Toggle checked={!!config?.preferences.start_minimized} onChange={v=>void savePrefs({start_minimized:v})}/></div><div className="setting-row"><div><strong>开机启动</strong><small>登录 Windows 后在托盘后台运行。</small></div><Toggle checked={!!config?.preferences.start_at_login} onChange={v=>void savePrefs({start_at_login:v})}/></div></div></Section><Section title="应用信息"><div className="settings-stack"><div className="setting-row"><div><strong>数据目录</strong><small>{status?.data_dir}</small></div><FileText size={17} className="muted"/></div><div className="setting-row"><div><strong>版本</strong><small>AI News Desktop</small></div><Pill>0.5.0</Pill></div><div className="setting-row"><div><strong>日志</strong><small>后台错误会写入桌面进程日志。</small></div><Pill>查看日志待启用</Pill></div></div></Section></>}
    </>}</div></main>{selected&&<div className="drawer-backdrop" onClick={()=>setSelected(null)}><aside className="article-drawer" onClick={e=>e.stopPropagation()}><div className="drawer-top"><span>新闻详情</span><button className="icon-button" aria-label="关闭新闻详情" onClick={()=>setSelected(null)}><X size={18}/></button></div><div className="drawer-content"><div className="feed-meta"><strong>{selected.organization}</strong><span>{CATEGORY[selected.category]}</span><span>{dateText(selected.published_at)}</span></div><h2>{selected.title}</h2>
      <div className="article-excerpt"><h3>来源摘录</h3><p>{selected.summary}</p></div>
      {config&&config.llm.mode!=='disabled'&&<FullArticleAnalysis key={JSON.stringify([selected.id,selected.updated_at,config.llm.mode,config.llm.provider,config.llm.model,config.llm.base_url,config.news_filter.language])} id={selected.id} preview={preview}/>}
      {selected.chinese_summary&&<details className="notification-summary"><summary>简短 AI 摘要</summary><p>{selected.chinese_summary}</p></details>}{selected.importance_score!==undefined&&<p className="importance">重要性：{selected.importance_score} / 100</p>}<div className="drawer-actions"><button className="primary" onClick={()=>void openUrl(selected.canonical_url)}><ExternalLink size={15}/> 阅读原文</button><button className="secondary" onClick={()=>{void act('set_read',{id:selected.id,read:!selected.read_at});setSelected(null)}}>{selected.read_at?'标为未读':'标为已读'}</button></div></div></aside></div>}</div>
}

function NumberSetting({title,value,onSave,min,max}:{title:string;value:number;onSave:(v:number)=>void;min:number;max?:number}){return <div className="setting-row"><div><strong>{title}</strong></div><input className="number-input" type="number" min={min} max={max} value={value} onChange={e=>{const n=Number(e.target.value);if(Number.isInteger(n)&&n>=min&&(max===undefined||n<=max))onSave(n)}}/></div>}
