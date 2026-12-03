export type Role = "ADMIN" | "LAWYER" | "OPERATOR";

export type AppealRow = {
  id: string;
  external_id: string;
  source: string;
  title?: string | null;
  text: string;
  applicant_name?: string | null;
  building_id?: string | null;
  received_at?: string | null;
  due_at?: string | null;
  status: string;
  error?: string | null;
};

export type SimilarCase = {
  id: string;
  external_id: string;
  appeal_text: string;
  received_at?: string | null;
  decision_text?: string | null;
  decision_file_uri?: string | null;
  retrieval_score?: number;
};

export type GarantReference = { text: string; topic: number; source_quote: string };

export type DraftProgress = {
  stage: "retrieval" | "context" | "generating" | "correcting" | "sources" | "reviewing" | "saving";
  iteration: number | null;
  max_iterations?: number;
};

export type DraftQualityReview = {
  status: "PASSED" | "NEEDS_REVISION" | "MANUAL_REQUIRED";
  iteration: number;
  max_iterations?: number;
  total: number | null;
  scores: Record<"legal_correctness" | "legal_citations" | "factual_accuracy" | "completeness" |
    "structure_style" | "risk_safety", number> | null;
  errors: string[];
  recommendations: string[];
};

export type DraftPayload = {
  quality_review?: DraftQualityReview;
  review_run_id?: string;
  generation_instruction?: string;
  instruction_warning?: string | null;
  garant_references?: GarantReference[];
  variants?: { garant_references?: GarantReference[] }[];
  garant_report?: { checked_at: string; notice: string; warnings: string[]; sources: { topic: number; name: string; url: string; status?: string; text: string }[] } | null;
  full_text: string;
  missing_information: string[];
  warnings: string[];
  template_code?: string;
  template_version?: number;
};

export type Draft = {
  id: string;
  status: string;
  edited_text: string;
  document_uri?: string | null;
  ai_payload: DraftPayload | string;
  chat?: DraftChatMessage[];
};

export type DraftChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  snapshot_text: string;
  created_at: string;
};

export type AppealDetail = AppealRow & {
  legal_required: true;
  context: { key: string; status: string; data: unknown; source: string; warning?: string }[];
  similar_cases: SimilarCase[];
  draft?: Draft | null;
  audit: AuditRow[];
};

export type TemplateRow = {
  id: string;
  name: string;
  filename: string;
  body: string;
  indexed: boolean;
};

export type AuditRow = {
  id: string;
  appeal_id?: string | null;
  action: string;
  actor?: string | null;
  details: string;
  created_at: string;
};
