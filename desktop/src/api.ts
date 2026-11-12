import { invoke } from '@tauri-apps/api/core';

export type Article = {id:string; title:string; summary:string; chinese_summary?:string; importance_score?:number; source:string; organization:string; category:string; canonical_url:string; published_at:string; updated_at:string|null; fetched_at:string|null; first_seen_at:string; status:string; read_at:string|null};
export type Feed = {name:string; url:string; enabled:boolean; organization:string; type:string; category:string};
export type Config = {sources:Feed[]; refresh_minutes:number; max_notifications_per_cycle:number; notifications_enabled:boolean; home_source_quota:number; default_view:string; default_sort:string; benchmark_refresh_hours:number; notifications:{categories:string[]; exclude_keywords:string[]; sources:string[]; research:boolean}; llm:{mode:string; provider:string; model:string; base_url?:string; has_api_key:boolean; max_articles_per_day:number; max_requests_per_day:number; monthly_budget_usd:number|null}; news_filter:{min_importance_score:number; min_relevance_score:number; language:string}; preferences:{theme:string; language:string; start_minimized:boolean; minimize_to_tray:boolean; quiet_start:string; quiet_end:string; daily_digest:boolean; start_at_login:boolean}};
export type Status = {monitoring:boolean; last_refresh:string|null; next_refresh:string|null; last_result:{feeds_ok:number;feeds_failed:number;articles_added:number;notified:number}|null; article_count:number; new_count:number; source_status:Record<string,{state:string;last_attempt:string;last_success:string|null;last_error:string;articles_added:number}>; data_dir:string; usage:{requests_today:number;articles_today:number;estimated_cost_month_usd:number}; refresh_state?:'idle'|'running'|'complete'|'failed'; refresh_error?:string; initial_fetch?:boolean};
export type State = {status:Status; config:Config; articles:Article[]};
export type NewsResponse = {items:Article[]; total:number; organizations:string[]};
export type ByokProvider = {
  id:string; name:string; base_url:string; docs:string; default_model:string; default_region:string;
  custom:boolean; regions:{id:string; name:string; base_url:string}[];
};
export type ByokConnection = {
  model:string; region:string; base_url:string; request_timeout:number; verified_at:string|null;
};
export type ByokOperation = {
  provider?:string; status?:'running'|'complete'|'failed'; message?:string;
};
export type ByokState = {
  providers:ByokProvider[]; connections:Record<string, ByokConnection>; active:string|null;
  operation:ByokOperation; credential_warning:string|null;
};
export type ModelCatalog = {
  models:{id:string; name:string; tier:string; description:string; capabilities:string[]}[];
  source:'preset'|'official'|'cache'; synced_at:string|null; verified_at:string|null;
  can_refresh:boolean; loading:boolean; error:string|null;
};
export type ArticleAnalysis =
  | {status:'idle'|'running'; stage?:'fetching'|'analyzing'; content_origin?:string}
  | {status:'complete'; summary:string; coverage:'full'|'partial'|'excerpt'; content_reason?:string}
  | {status:'unavailable'|'failed'; reason:string; content_reason?:string};
export type BenchmarkRecord = {
  model:string; model_version:string|null; score:number; evaluated_at:string|null; configuration:string|null; verification_type:string;
};
export type BenchmarkCohort = {id:string; label:string; records:BenchmarkRecord[]};
export type Benchmark = {
  id:string; name:string; description:string; dataset_version:string; metric:string;
  source_organization:string; source_url:string; leaderboard_url:string; verification_type:string;
  stale:boolean; loading:boolean; failed:boolean;
  snapshot:{retrieved_at:string; unit:'%'; direction:'higher'; cohorts:BenchmarkCohort[]}|null;
};
export async function command<T>(method:string, params:Record<string,unknown>={}):Promise<T> {
  return invoke<T>('backend_command', {method, params});
}
