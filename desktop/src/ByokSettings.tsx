import {useEffect, useRef, useState, type FormEvent} from 'react';
import {openUrl} from '@tauri-apps/plugin-opener';
import {command, type ByokConnection, type ByokOperation, type ByokProvider, type ByokState, type ModelCatalog} from './api';

const catalogSource = {preset:'官方预设', official:'官方 API', cache:'本地缓存'};
const capabilityLabel:Record<string,string> = {text:'文本', reasoning:'推理', structured:'结构化输出', json:'JSON 输出'};
const timestamp = (value:string) => new Date(value).toLocaleString('zh-CN');

export default function ByokSettings({preview, onChange}: {preview:boolean; onChange:()=>Promise<void>}) {
  const [data, setData] = useState<ByokState>();
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (preview) return;
    let live = true;
    let timer:ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const next = await command<ByokState>('get_byok');
        if (!live) return;
        setData(next);
        setSelected(current => next.providers.some(provider => provider.id === current)
          ? current : next.active || Object.keys(next.connections)[0] || next.providers[0]?.id || '');
        if (next.operation.status === 'running') {
          timer = setTimeout(() => void read(), 350);
        } else if (next.operation.status === 'complete') {
          void onChange();
        }
      } catch (cause) {
        if (live) {
          const message = String(cause);
          setError(message === 'Unknown command'
            ? '当前后台服务版本不支持 BYOK 设置。请从托盘彻底退出应用，再重新启动开发版或新版应用。'
            : '无法读取 BYOK 设置。请重试，或重新启动应用。');
        }
      }
    }
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [preview, revision]);

  async function act(method:string, params:Record<string,unknown>) {
    setBusy(true);
    setError('');
    try {
      if (method === 'configure_byok') {
        const operation = await command<ByokOperation>(method, params);
        setData(current => current && {...current, operation});
      } else {
        await command(method, params);
        await onChange();
      }
      setRevision(value => value + 1);
    } catch (cause) {
      setError(String(cause));
    } finally {
      setBusy(false);
    }
  }

  if (preview || !data) return <div className="form-grid byok-settings">
    <div className="byok-actions byok-feedback" role="status">
      {preview ? '请打开桌面开发窗口查看连接设置。' : error || '正在读取服务商…'}
      {error && <button className="secondary" onClick={() => {
        setError('');
        setRevision(value => value + 1);
      }}>重试</button>}
    </div>
  </div>;

  const provider = data.providers.find(item => item.id === selected);
  const active = data.providers.find(item => item.id === data.active);
  const pending = busy || data.operation.status === 'running';
  const feedback = error || (data.operation.provider === selected && {
    running:'正在验证模型…', complete:data.active === selected ? '验证成功，连接已启用。' : '', failed:data.operation.message,
  }[data.operation.status ?? 'running']);
  return <div className="form-grid byok-settings">
    {active && <p className="byok-status" role="status">
      <strong>当前连接</strong> {active.name} · {data.connections[active.id]?.model}
    </p>}
    <label>服务商
      <select value={selected} disabled={pending} onChange={event => {
        setSelected(event.target.value);
        setError('');
      }}>
        {data.providers.map(item => <option key={item.id} value={item.id}>
          {item.name}{data.active === item.id ? ' · 已启用' : data.connections[item.id] ? ' · 已保存' : ''}
        </option>)}
      </select>
    </label>
    {provider && <ConnectionForm key={provider.id} provider={provider} saved={data.connections[provider.id]}
      active={data.active === provider.id} pending={pending} act={act}/>}
    <div className="byok-feedback" aria-live="polite" hidden={!feedback && !data.credential_warning}>
      {feedback}
      {data.credential_warning && <p>{data.credential_warning}</p>}
    </div>
  </div>;
}

function ConnectionForm({provider, saved, active, pending, act}: {
  provider:ByokProvider; saved?:ByokConnection; active:boolean; pending:boolean;
  act:(method:string, params:Record<string,unknown>)=>Promise<void>;
}) {
  const [model, setModel] = useState(saved?.model ?? provider.default_model);
  const [manualModel, setManualModel] = useState(provider.custom);
  const [region, setRegion] = useState(saved?.region || provider.default_region);
  const [baseUrl, setBaseUrl] = useState(saved?.base_url ?? '');
  const [timeout, setTimeoutValue] = useState(String(saved?.request_timeout ?? 20));
  const [apiKey, setApiKey] = useState('');
  const [catalog, setCatalog] = useState<ModelCatalog>();
  const [catalogError, setCatalogError] = useState('');
  const [syncCount, setSyncCount] = useState(0);
  const lastSyncCount = useRef(0);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [sourceError, setSourceError] = useState('');

  useEffect(() => {
    let live = true;
    let timer:ReturnType<typeof setTimeout>;
    async function read(refresh = false) {
      try {
        const next = await command<ModelCatalog>('get_byok_catalog', {provider:provider.id, refresh});
        if (!live) return;
        setCatalog(next);
        setCatalogError('');
        if (next.loading) timer = setTimeout(() => void read(), 500);
      } catch {
        if (live) setCatalogError('无法读取模型目录。');
      }
    }
    const manual = syncCount !== lastSyncCount.current;
    lastSyncCount.current = syncCount;
    void read(manual);
    return () => { live = false; clearTimeout(timer); };
  }, [provider.id, saved?.verified_at, syncCount]);

  const regional = provider.regions.find(option => option.id === region);
  const endpointChanged = Boolean(saved && (baseUrl.trim() !== saved.base_url || region !== saved.region));
  const changed = !saved || endpointChanged || model.trim() !== saved.model
    || Number(timeout) !== saved.request_timeout || Boolean(apiKey.trim());
  const modelInfo = catalog?.models.find(item => item.id === model);
  const disableSubmit = pending || !model.trim() || (!saved || endpointChanged) && !apiKey.trim()
    || provider.custom && !baseUrl.trim() || !timeout || Number(timeout) < 1 || Number(timeout) > 120;

  function verify(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disableSubmit) return;
    void act('configure_byok', {provider:provider.id, model:model.trim(), region,
      base_url:baseUrl.trim(), request_timeout:Number(timeout), api_key:apiKey});
    setApiKey('');
  }

  return <form onSubmit={verify}>
    <fieldset className="form-grid byok-fields" disabled={pending}>
      {!provider.custom && <label className="wide">模型
        <select value={manualModel ? '' : model} onChange={event => {
          setManualModel(!event.target.value);
          if (event.target.value) setModel(event.target.value);
        }}>
          {!modelInfo && model && <option value={model}>{model} · 当前选择</option>}
          {catalog?.models.map(item => <option key={item.id} value={item.id}>
            {item.name}{item.tier ? ' · ' + item.tier : ''}{item.id === provider.default_model ? ' · 推荐' : ''}
          </option>)}
          <option value="">手动填写模型 ID（高级设置）</option>
        </select>
      </label>}
      {modelInfo && !manualModel && <p className="wide byok-model-info">
        <code>{modelInfo.id}</code> · {modelInfo.description}
        {modelInfo.capabilities.length > 0 && <small>{modelInfo.capabilities.map(value => capabilityLabel[value] ?? value).join(' · ')}</small>}
      </p>}
      {!provider.custom && <div className="wide byok-catalog">
        <span>{catalog ? catalogSource[catalog.source] : '正在读取目录'}
          {catalog?.synced_at ? ' · 上次同步 ' + timestamp(catalog.synced_at)
            : catalog?.verified_at ? ' · 核验 ' + catalog.verified_at : ''}
          {catalog?.loading && ' · 正在同步…'}
        </span>
        {provider.docs && <button type="button" className="text-button" onClick={() => {
          setSourceError('');
          void openUrl(provider.docs).catch(() => setSourceError('无法打开官方文档。'));
        }}>官方文档</button>}
        {!endpointChanged && catalog?.can_refresh && <button type="button" className="secondary"
          disabled={catalog.loading} onClick={() => setSyncCount(value => value + 1)}>刷新模型列表</button>}
      </div>}
      {(catalogError || catalog?.error || sourceError) && <p className="wide byok-feedback" role="status">
        {catalogError || catalog?.error || sourceError}
        {catalogError && <button type="button" className="secondary" onClick={() => setSyncCount(value => value + 1)}>重试</button>}
      </p>}
      {provider.custom && <p className="wide byok-model-info">请在高级设置中填写网关提供的 HTTPS Base URL 和模型 ID。</p>}
      <label className="wide"><span>API Key {saved && <span className="muted">· 已保存</span>}</span>
        <input type="password" autoComplete="new-password" value={apiKey} onChange={event => setApiKey(event.target.value)}
          placeholder={saved && !endpointChanged ? '••••••••（留空使用已保存的 Key）' : '输入该服务商的 API Key'}/>
      </label>
      <details className="wide byok-advanced" open={manualModel && !provider.custom ? true : undefined}>
        <summary>高级设置</summary>
        <div className="form-grid">
          {provider.regions.length > 0 && <label>地域
            <select value={region} onChange={event => setRegion(event.target.value)}>
              {provider.regions.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
            </select>
          </label>}
          <label>请求超时（秒）
            <input type="number" min={1} max={120} step="any" value={timeout} onChange={event => setTimeoutValue(event.target.value)}/>
          </label>
          <label className="wide">Base URL {provider.custom ? '（必填）' : '（留空使用官方地址）'}
            <input type="text" value={baseUrl} onChange={event => setBaseUrl(event.target.value)} placeholder={regional?.base_url || provider.base_url || 'https://…'}/>
          </label>
          <label className="wide">模型 ID {provider.custom ? '（必填）' : '手动覆盖'}
            <input value={manualModel ? model : ''} placeholder={model || provider.default_model} onChange={event => {
              setManualModel(Boolean(event.target.value) || provider.custom);
              setModel(event.target.value || provider.default_model);
            }}/>
          </label>
        </div>
      </details>
      <div className="wide byok-actions">
        {changed && <button type="submit" className="primary" disabled={disableSubmit}>
          {saved && apiKey ? '验证并更新 Key' : saved && model !== saved.model ? '验证并更换模型' : '验证并启用'}
        </button>}
        {saved && !active && !changed && <button type="button" className="primary"
          onClick={() => void act('activate_byok', {provider:provider.id})}>启用</button>}
        {saved && !saved.verified_at && !changed && <button type="submit" className="secondary">验证旧版连接</button>}
        {saved && <button type="button" className="secondary" onClick={() => setConfirmDelete(true)}>删除连接</button>}
        {saved?.verified_at && <small>上次验证 {timestamp(saved.verified_at)}</small>}
        {saved && !saved.verified_at && <small>已从旧版迁移 · 尚未重新验证</small>}
      </div>
      {confirmDelete && <div className="wide byok-actions" role="group" aria-label="确认删除连接">
        <span>删除 {provider.name} 连接及其保存的 Key？{active && '此操作会关闭 AI 分析。'}</span>
        <button type="button" className="secondary" onClick={() => {
          setConfirmDelete(false);
          setApiKey('');
          void act('delete_byok', {provider:provider.id});
        }}>确认删除</button>
        <button type="button" className="secondary" onClick={() => setConfirmDelete(false)}>取消</button>
      </div>}
    </fieldset>
  </form>;
}
