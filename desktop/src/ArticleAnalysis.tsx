import { useEffect, useState } from 'react';
import { Sparkles } from 'lucide-react';
import { command, type ArticleAnalysis } from './api';

const REASONS: Record<string,string> = {
  content:'原文获取失败，当前仅提供来源摘录。',
  quota:'已达到 API 用量或预算上限，当前仅提供来源摘录。',
  input_limit:'当前输入额度无法容纳足够的原文内容。',
  provider:'AI 服务未就绪，请检查服务商和 API 设置。',
  response:'API 调用失败，请检查 API 设置或重试。',
  busy:'当前有多个分析请求，请稍后再试。',
};

const CONTENT_REASONS: Record<string,string> = {
  timeout:'来源请求超时。', http:'来源返回 HTTP 错误或拒绝访问。',
  robots:'无法读取来源访问规则。', restricted:'来源限制正文提取。',
  extraction:'页面没有可确认的正文，可能需要动态加载。', network:'无法连接来源网站。',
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
      {running && <p>{analysis?.status === 'running' && analysis.stage === 'analyzing'
        ? analysis.content_origin === 'excerpt' ? '仅获取到来源摘录，正在生成简要摘要…' : '正文已获取，正在分析…'
        : '正在获取正文…'}</p>}
      {analysis?.status === 'idle' && !running && <p>尚未分析。点击后将使用已配置的 AI API。</p>}
      {analysis?.status === 'complete' && <>
        <div className="analysis-coverage">{analysis.coverage === 'excerpt' ? 'LLM 分析完成 · 基于来源摘录' : analysis.coverage === 'full' ? 'LLM 分析完成 · 已提取的原文正文' : 'LLM 分析完成 · 仅依据提取的部分正文'}</div>
        <p className="analysis-summary">{analysis.summary}</p>
      </>}
      {(analysis?.status === 'unavailable' || analysis?.status === 'failed') && !running &&
        <p>{REASONS[analysis.reason] ?? '目前只能显示来源摘录。'} {analysis.content_reason && CONTENT_REASONS[analysis.content_reason]}</p>}
    </div>
    {analysis && analysis.status !== 'complete' &&
      <button className="secondary" disabled={running} onClick={() => void analyze()}><Sparkles size={14}/> 分析原文</button>}
  </section>;
}
