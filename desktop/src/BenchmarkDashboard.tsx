import { useCallback, useEffect, useRef, useState } from 'react';
import { ExternalLink, RefreshCw } from 'lucide-react';
import { openUrl } from '@tauri-apps/plugin-opener';
import { command, type Benchmark } from './api';

const timestamp = (value:string) => new Date(value).toLocaleString('zh-CN', {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'
});
const formatScore = new Intl.NumberFormat('zh-CN', { maximumFractionDigits:4 });

export default function BenchmarkDashboard({preview}: {preview:boolean}) {
  const [boards, setBoards] = useState<Benchmark[]>([]);
  const [boardId, setBoardId] = useState('');
  const [cohortId, setCohortId] = useState('');
  const [selected, setSelected] = useState(0);
  const [error, setError] = useState(false);
  const [requesting, setRequesting] = useState(false);
  const request = useRef(0);

  const load = useCallback(async (refreshId?:string) => {
    const revision = ++request.current;
    setRequesting(true);
    try {
      const result = await command<Benchmark[]>('get_benchmarks', refreshId ? {refresh_id:refreshId} : {});
      if (revision !== request.current) return;
      setBoards(result);
      setError(false);
    } catch {
      if (revision === request.current) setError(true);
    } finally {
      if (revision === request.current) setRequesting(false);
    }
  }, []);

  useEffect(() => {
    if (!preview) void load();
    return () => {request.current++};
  }, [preview, load]);
  const loading = boards.some(board => board.loading);
  useEffect(() => {
    if (!loading || requesting || error) return;
    const timer = setTimeout(() => void load(), 900);
    return () => clearTimeout(timer);
  }, [boards, loading, requesting, error, load]);

  const board = boards.find(value => value.id === boardId) ?? boards[0];
  const cohorts = board?.snapshot?.cohorts ?? [];
  const cohort = cohorts.find(value => value.id === cohortId) ?? cohorts[0];
  const visible = cohort?.records.slice(0, 10) ?? [];
  const record = visible[selected] ?? visible[0];
  const refreshed = board?.snapshot?.retrieved_at;
  const status = board?.loading ? '正在更新评测数据…' : board?.failed ? (refreshed ? '更新失败 · 显示上次保存的结果' : '暂时无法获取评测数据') :
    refreshed ? (board.stale ? '本地快照 · 已超过刷新间隔' : '本地快照') : '暂无可用快照';

  return <>
    <div className="page-title">
      <div><div className="eyebrow">MODEL BENCHMARKS</div><h1>基准评测</h1><p>浏览评测维护方发布的模型成绩与评测配置。</p></div>
      <button className="secondary" disabled={preview || requesting || (board?.loading && !error)}
        onClick={() => void load(board?.id)}><RefreshCw size={15}/> 刷新评测</button>
    </div>
    {error && <div className="error-banner" role="status">无法连接评测服务。请点击「刷新评测」重试。</div>}
    {board && <div className="benchmark-toolbar">
      <label>评测<select value={board.id} onChange={event => {
        setBoardId(event.target.value); setCohortId(''); setSelected(0);
      }}>{boards.map(value => <option key={value.id} value={value.id}>{value.name}</option>)}</select></label>
      {cohorts.length > 1 && <label>评测配置<select value={cohort?.id} onChange={event => {
        setCohortId(event.target.value); setSelected(0);
      }}>{cohorts.map(value => <option key={value.id} value={value.id}>{value.label}</option>)}</select></label>}
      <span role="status">{status}{refreshed && <> · 抓取于 {timestamp(refreshed)}</>}</span>
    </div>}
    <section className="section benchmark-panel" aria-label="模型成绩">
      {board && <div className="benchmark-heading">
        <div><h2>{board.name}</h2><p>{board.dataset_version}</p></div>
        <span className="pill blue">{board.metric} · % · 越高越好</span>
      </div>}
      {visible.length ? <>
        <div className="benchmark-chart">
          <div className="benchmark-axis" aria-hidden="true"><span/><div>{[0,25,50,75,100].map(tick => <span key={tick}>{tick}%</span>)}</div><span/></div>
          <ol aria-label={`${board.name} · ${board.metric} · ${cohort?.label}`}>
            {visible.map((row, index) => <li key={index}><button
              className="benchmark-row" aria-pressed={row === record} onClick={() => setSelected(index)}
              title={row.model_version ?? row.model}>
              <span className="benchmark-model">{row.model}</span>
              <span className="benchmark-track" aria-hidden="true"><span style={{width:`${row.score}%`}}/></span>
              <strong>{formatScore.format(row.score)}%</strong>
            </button></li>)}
          </ol>
        </div>
        {record && <div className="benchmark-detail" aria-live="polite">
          <strong>{record.model}</strong>
          <span>模型版本 {record.model_version ?? '未知'}</span>
          <span>评测日期 {record.evaluated_at ?? '未知'}</span>
          <span>{record.verification_type === 'maintainer_checked' ? '维护方执行或核验' : '维护方公开发布'}</span>
          <span>{record.configuration ?? '运行配置未知'}</span>
        </div>}
      </> : <div className="empty" role="status">{preview ? '请在桌面应用中加载评测结果。' :
        (!board && !error) || board?.loading ? '正在加载评测结果…' : '没有可展示的评测结果。'}</div>}
    </section>
    {board && <section className="section benchmark-source">
      <div><h2>评测来源</h2><p>{board.description}</p>
        <p>{board.source_organization} · {board.verification_type === 'maintainer_checked' ? '维护方执行或核验' : '维护方公开发布'}</p></div>
      <div className="benchmark-links">
        <button className="text-button" onClick={() => void openUrl(board.leaderboard_url)}><ExternalLink size={14}/> 官方评测</button>
        {board.source_url !== board.leaderboard_url &&
          <button className="text-button" onClick={() => void openUrl(board.source_url)}><ExternalLink size={14}/> 原始数据</button>}
      </div>
    </section>}
  </>;
}
