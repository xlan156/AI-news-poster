import { useEffect, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { command, type ArticleAnalysis } from './api';

const REASONS: Record<string,string> = {
  content:'暂时无法获取可分析的原文，当前仅提供来源摘录。',
  quota:'已达到 API 用量或预算上限，当前仅提供来源摘录。',
  input_limit:'当前输入额度无法容纳足够的原文内容。',
  provider:'AI 服务未就绪，请检查服务商和 API 设置。',
  response:'解读请求失败，请检查 API 设置或重试。',
  busy:'当前有多个分析请求，请稍后再试。',
};

export default function FullArticleAnalysis({ id, preview }: {id:string; preview:boolean}) {
  const [analysis, setAnalysis] = useState<ArticleAnalysis | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (preview) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const next = await command<ArticleAnalysis>('get_article_analysis', {id});
        if (!active) return;
        setAnalysis(next);
        if (next.status === 'running') timer = setTimeout(read, 850);
      } catch {
        if (active) setAnalysis({status:'failed', reason:'response'});
      }
    }
    if (analysis === null || analysis.status === 'running') timer = setTimeout(read, analysis ? 850 : 0);
    return () => {active = false; clearTimeout(timer)};
  }, [id, analysis?.status, preview]);

  async function analyze() {
    setSubmitting(true);
    try {
      setAnalysis(await command<ArticleAnalysis>('analyze_article', {id}));
    } catch {
      setAnalysis({status:'failed', reason:'response'});
    } finally {
      setSubmitting(false);
    }
  }

  const running = analysis?.status === 'running' || submitting;
  return <section className="article-analysis" aria-label="AI 解读">
    <h3><Sparkles size={16}/> AI 解读</h3>
    <div role="status">
      {preview && <p>请在桌面应用中分析原文。</p>}
      {!preview && analysis === null && <p>正在读取解读状态…</p>}
      {running && <p>正在获取原文并生成解读…</p>}
      {analysis?.status === 'idle' && !running && <p>尚未分析。点击后将使用已配置的 AI API。</p>}
      {analysis?.status === 'complete' && <>
        <div className="analysis-coverage">{analysis.coverage === 'full' ? '已完成 · 已提取的原文正文' : '已完成 · 仅依据提取的部分正文'}</div>
        <p className="analysis-summary">{analysis.summary}</p>
      </>}
      {(analysis?.status === 'unavailable' || analysis?.status === 'failed') && !running &&
        <p>{REASONS[analysis.reason] ?? '目前只能显示来源摘录。'}</p>}
    </div>
    {analysis && analysis.status !== 'complete' &&
      <button className="secondary" disabled={running} onClick={() => void analyze()}><Sparkles size={14}/> 分析原文</button>}
  </section>;
}
