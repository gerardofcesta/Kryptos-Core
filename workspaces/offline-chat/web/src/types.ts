export type AppTab = "chat" | "engines" | "programs" | "models" | "prompts" | "batch" | "table";
export interface TelemetryData {
  gpu?: {
    available?: boolean;
    name?: string | null;
    vramUsedMb?: number;
    vramFreeMb?: number;
    vramTotalMb?: number;
    vramUsedGb?: number;
    vramTotalGb?: number;
    vramFreeGb?: number;
    vramUsedPct?: number;
    tempC?: number | null;
    powerW?: number | null;
    powerLimitW?: number | null;
    utilPct?: number | null;
    memoryUsedMb?: number;
    memoryFreeMb?: number;
    memoryTotalMb?: number;
    memoryUsedGb?: number;
    memoryFreeGb?: number;
    memoryTotalGb?: number;
    memoryUsedPct?: number;
    temperatureC?: number | null;
    powerDrawW?: number | null;
    utilizationPct?: number | null;
  };
  ram?: {
    totalGb?: number;
    usedGb?: number;
    freeGb?: number;
    usedPct?: number;
    swapWarning?: boolean;
    heavyReady?: boolean;
    heavyMoeMinFreeGb?: number;
    heavyMoeSafe?: boolean;
  };
  disk?: {
    drive?: string;
    totalGb?: number;
    usedGb?: number;
    freeGb?: number;
    usedPct?: number;
  };
  backends?: {
    ollama?: {
      online?: boolean;
      url?: string;
      models?: string[];
      activeModel?: string | null;
      activeModels?: Array<{ name: string; sizeVramGb?: number }>;
    };
    heavy?: {
      online?: boolean;
      url?: string;
      models?: string[];
      activeModel?: string | null;
      name?: string | null;
      quant?: string | null;
      backend?: string | null;
    };
    heavyMoe?: {
      online?: boolean;
      url?: string;
      models?: string[];
      activeModel?: string | null;
      name?: string | null;
      quant?: string | null;
      backend?: string | null;
    };
    lmstudio?: {
      online?: boolean;
      url?: string;
      models?: string[];
      activeModel?: string | null;
    };
  };
  privacy?: Record<string, unknown>;
}

export interface PromptPreset {
  id: string;
  name: string;
  description?: string;
  recommended_temperature?: number;
  language?: string;
  version?: string;
  target_models?: string[];
  content: string;
  protected?: boolean;
  /** Built-in instructions exist once for each interface language: `shown_in` says which one lists them. */
  meta?: { shown_in?: string };
}

export interface EphemeralDocMeta {
  doc_id: string;
  source_file: string;
  page_count: number;
  /** Pages without selectable text, usually scans: the model never reads them. */
  skipped_pages?: number[];
  chunk_count?: number;
}

export interface DocumentSearch {
  search_status: "ok" | "no_documents" | "expired" | "no_match";
  search_mode: "lexical" | "hybrid";
  semantic: { status: string; model: string | null; ready: number; total: number };
  coverage: { documents: number; with_passages: number; without_passages: string[]; expired: number };
  results: RagHit[];
  context_message: { role: "user"; content: string } | null;
  error?: string;
}

export interface RagHit {
  doc_id?: string;
  chunk_id?: string;
  filename: string;
  source_file?: string;
  page?: number;
  page_start?: number;
  page_end?: number;
  line_start?: number | null;
  line_end?: number | null;
  chunk_index?: number;
  score: number;
  text: string;
  citation: string;
  mode?: string;
  collection?: string;
}

export interface RagStatus {
  ok?: boolean;
  ghost?: {
    collections?: Record<string, { chunks?: number; documents?: number }>;
    total_chunks?: number;
  };
  vault?: {
    location?: string;
    collections?: Record<string, { chunks?: number; documents?: number; code?: string }>;
    total_chunks?: number;
  };
  semantic?: DocumentSearch["semantic"];
}

export interface LedgerEntry {
  app_id: string;
  workflow_id: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  requests: number;
  retries: number;
  escalations: number;
  estimated_cost_usd: number;
  budget: {
    max_tokens: number;
    max_cost_usd: number;
    remaining_tokens: number;
    remaining_cost_usd: number;
    exceeded: boolean;
  };
  by_model?: Record<string, Record<string, number>>;
}

export interface LedgerSnapshot {
  ok?: boolean;
  retention_mode?: string;
  storage?: string;
  totals: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    requests: number;
    retries: number;
    escalations: number;
    estimated_cost_usd: number;
  };
  entries: LedgerEntry[];
  workflows?: LedgerEntry[];
}

export interface ModelInventoryItem {
  name: string;
  rel_path: string;
  relative_path?: string;
  size_bytes: number;
  size_gb: number;
  ext: string;
  format?: string;
  manifest_sha256?: string | null;
}

export interface ModelfileItem {
  name: string;
  filename: string;
  path: string;
  from?: string | null;
  num_ctx?: number | null;
  parameters?: Record<string, string>;
}

export interface ModelInventoryResponse {
  ok: boolean;
  models_dir: string;
  models_dir_source: string;
  count: number;
  models: ModelInventoryItem[];
  modelfiles: ModelfileItem[];
}

export interface ModelVerifyResponse {
  ok: boolean;
  status: "VERIFIED" | "MISMATCH" | "UNVERIFIED_NO_MANIFEST" | "MISSING";
  verified: boolean;
  path: string;
  rel_path?: string;
  size_bytes?: number;
  size_gb?: number;
  computed_sha256?: string;
  actual_sha256?: string;
  expected_sha256?: string | null;
  error?: string;
}

export interface HardwareWizardResponse {
  ok: boolean;
  profile_id: string;
  label: string;
  gpu_name: string;
  vram_gb: number;
  ram_gb: number;
  free_disk_gb: number;
  recommended_tier: string;
  num_ctx: number;
  heavy_moe_enabled: boolean;
  heavy_moe_ctx: number;
  heavy_moe_ram_gb: number;
  heavy_moe_min_free_ram_gb: number;
  wsl_memory_gb: number;
  local_llm_models_dir: string;
  models_dir_warning?: string | null;
  vram_known?: boolean;
  alternatives?: Array<{ model: string; num_ctx: number }>;
  recommended_models: {
    fast: string | null;
    balanced: string | null;
    heavy: string | null;
  };
  env_overrides: Record<string, string>;
}

export interface TuningSliderBounds {
  min: number;
  recommended: number;
  max_safe: number;
  active?: number | null;
  steps?: number[];
  zones: {
    green_max: number;
    amber_max: number;
    hard_max: number;
  };
}

export interface TuningBoundsResponse {
  ok: boolean;
  layer: string;
  fast_ctx: TuningSliderBounds;
  heavy_ram_limit_gb: TuningSliderBounds;
  heavy_ctx: TuningSliderBounds;
  budget: {
    vram_total_gb: number;
    vram_free_gb: number;
    ram_total_gb: number;
    ram_free_gb: number;
    os_vram_reserve_gb: number;
    os_ram_reserve_gb: number;
    usable_vram_gb: number;
    usable_ram_gb: number;
    model_params_b: number;
    model_weights_gb: number;
    kv_quant: string;
    kv_gb_per_1k: number;
    heavy_kv_gb_per_1k: number;
    kv_budget_vram_gb: number;
    vk_host_pool_gb: number;
    colibri_planner_used: boolean;
    model_name: string | null;
    weights_known: boolean;
    used_by_others_gb: number;
  };
}

export interface TuningAdvisorKbHit {
  chunk_id: string;
  source_file: string;
  heading?: string | null;
  citation: string;
  score: number;
  text: string;
}

export interface TuningAdvisorResponse {
  ok: boolean;
  mode: "llm+kb" | "kb_only_fallback";
  question: string;
  recommended: {
    fast_ctx: number;
    heavy_ram_limit_gb: number;
    heavy_ctx: number;
  };
  raw_recommendation: {
    fast_ctx: number;
    heavy_ram_limit_gb: number;
    heavy_ctx: number;
  };
  clamped: boolean;
  explanation: string;
  warnings: string[];
  kb_hits: TuningAdvisorKbHit[];
  bounds: TuningBoundsResponse;
}

export type FitOutcome = "fits" | "partly" | "does_not_fit" | "unknown";

export interface HardwareFitInfo {
  outcome: FitOutcome;
  required_gb: number | null;
  available_vram_gb: number;
  free_ram_gb: number;
  est_tok_s: number | null;
}

export interface ModelCatalogItem {
  id: string;
  name: string;
  tier: "cpu" | "vram_8gb" | "vram_16gb" | "vram_24gb+" | string;
  role: "fast_tools" | "general" | "heavy_moe" | "embeddings" | string;
  backend: "ollama" | "gguf";
  ollama_tag?: string;
  filename?: string;
  vram_required_gb: number;
  ram_required_gb: number;
  disk_required_gb: number;
  params_b?: number;
  expected_sha256?: string | null;
  sha256_note?: string;
  summary?: string;
  summary_it?: string;
  license_spdx?: string;
  has_download_source?: boolean;
  fits_hardware: "optimal" | "tight" | "too_large" | "unknown";
  fits_reason: string;
  hardware_fit?: HardwareFitInfo;
  installed: boolean;
}

export interface PreparedDownloadInfo {
  ok: boolean;
  download_token: string;
  model_id: string;
  backend: "ollama" | "gguf" | string;
  source_url: string;
  filename?: string | null;
  exact_gb: number | null;
  estimated_gb: number | null;
  target_exists: boolean;
  free_disk_bytes: number;
  free_disk_gb: number;
  sufficient_disk: boolean | null;
  resume_offset_bytes: number;
  license_spdx: string;
  expected_sha256?: string | null;
  hardware_fit: HardwareFitInfo;
}

export interface DiscoveredLocalModel {
  source: string;
  name: string;
  path: string;
  size_bytes: number;
  size_gb: number;
  zero_copy: boolean;
  extra_disk_gb: number;
  hardware_fit: HardwareFitInfo;
}

export interface ModelCatalogResponse {
  ok: boolean;
  hardware: {
    gpu_name?: string | null;
    vram_total_gb: number;
    ram_total_gb: number;
    disk_free_gb: number;
  };
  models: ModelCatalogItem[];
  count: number;
}

export interface ModelPinShaResponse {
  ok: boolean;
  pinned: boolean;
  verified?: boolean;
  status: string;
  path?: string;
  rel_path?: string;
  sha256?: string;
  expected_sha256?: string;
  actual_sha256?: string;
  computed_sha256?: string;
  manifest_path?: string;
  error?: string;
}

export interface ModelPullProgressEvent {
  model_id: string;
  backend?: string;
  stage: "starting" | "downloading" | "verifying" | "completed" | "error";
  status?: string;
  completed?: number;
  total?: number;
  pct?: number;
  verified?: boolean;
  path?: string;
  sha256?: string;
  code?: string;
  error?: string;
}

export interface Spread {
  median: number;
  min: number;
  max: number;
}

export interface CompareAnswer {
  id: string;
  kind: string;
  passed: boolean;
  answer: string;
}

export interface CompareResult {
  model: string;
  status: "ok" | "skipped" | "error" | "cancelled";
  code?: string;
  error?: string;
  quantization?: string | null;
  size_gb?: number;
  load_s?: number;
  thinking?: string;
  memory?: { total_gb: number; video_gb: number } | null;
  speed?: { first_token_ms: Spread | null; read_tok_s: Spread | null; write_tok_s: Spread | null };
  quality?: { passed: number; total: number; answers: CompareAnswer[] };
}

export interface CompareEvent {
  stage: "started" | "model_started" | "progress" | "model_finished" | "completed" | "cancelled" | "failed" | "error";
  model?: string;
  index?: number;
  total?: number;
  phase?: "freeing_memory" | "loading" | "warm_up" | "speed" | "quality";
  step?: number;
  of?: number;
  result?: CompareResult;
  results?: CompareResult[];
  card_markdown?: string;
  error?: string;
}

export interface BatchWatchdogStatus {
  triggered: boolean;
  can_resume: boolean;
  reason?: string | null;
  gpu_temp_c?: number | null;
  free_ram_gb?: number | null;
  unknown_sensors?: string[];
  checked_at?: string | null;
  thresholds: {
    enabled: boolean;
    max_gpu_temp_c: number;
    cooldown_gpu_temp_c: number;
    min_free_ram_gb: number;
    resume_free_ram_gb: number;
    poll_interval_sec: number;
  };
}

export interface BatchJobItem {
  job_id: string;
  task_type: "translate_paragraphs" | "bulk_summarize" | "code_docstring_audit" | "jsonl_extract" | string;
  model: string;
  max_safe_ctx: number;
  chunk_chars: number;
  target_language: string;
  instruction: string;
  persist_checkpoint: boolean;
  status: "queued" | "running" | "paused" | "paused_watchdog" | "completed" | "completed_with_errors" | "cancelled" | "failed" | string;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  total_chunks: number;
  completed_chunks: number;
  failed_chunks: number;
  progress_pct: number;
  eta_seconds?: number | null;
  watchdog_pause_count: number;
  watchdog_reason?: string | null;
  error?: string | null;
  checkpoint_error?: string | null;
  chunks?: Array<{ index: number; status: string; output_text?: string; error?: string | null }>;
}

export interface IdeConfigItem {
  id: string;
  name: string;
  subtitle: string;
  filename: string;
  language: string;
  snippet: string;
  /** Set when the program works online: what it reads is sent to this company. */
  company?: string;
}

export interface IdeConfigsResponse {
  ok: boolean;
  gatewayUrl: string;
  openaiBaseUrl: string;
  mcpUrl: string;
  tokenPlaceholder: string;
  tokenStorageHint: string;
  configs: IdeConfigItem[];
}

export interface AccessKey {
  id: string;
  name: string;
  permissions: string[];
  created_at: string;
  expires_at: string | null;
  expired: boolean;
  last_used: string | null;
  always_filter: boolean;
}

export interface TableMessage {
  id: number;
  author: string;
  kind: "assistant" | "owner" | "local";
  text: string;
  done: boolean;
  status: "delivered" | "waiting" | "discarded";
  created_at: string;
}

export interface SharedTable {
  topic: string;
  status: "open" | "paused" | "limit" | "agreed";
  approve: boolean;
  blind: boolean;
  revealed: boolean;
  used: number;
  max_messages: number;
  version: number;
  seats: Array<{ name: string; role: string; joined: boolean; done: boolean; listening: boolean; stopped: boolean; seen_seconds_ago: number | null }>;
  messages: TableMessage[];
}

export interface TableResponse {
  ok: boolean;
  unchanged?: boolean;
  table?: SharedTable | null;
  code?: string;
  error?: string;
}

export interface AccessKeysResponse {
  ok: boolean;
  keys: AccessKey[];
  error?: string;
}

export interface DeveloperGatewayStatus {
  ok: boolean;
  enabled: boolean;
  pinned_port: number;
  fallback_range: string;
  active_port?: number | null;
  ephemeral_default: boolean;
  restart_required: boolean;
  runtime_discovery_file: string;
}
