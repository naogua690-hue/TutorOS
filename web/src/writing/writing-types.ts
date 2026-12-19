export type Track = "ielts_8_0" | "zhejiang_highschool";
export type TaskType =
  | "task1_academic" | "task1_gt" | "task2_essay"
  | "zj_zhongkao_20" | "zj_gaokao_app_15" | "zj_gaokao_cont_25";
export type SubmissionStatus = "pending" | "scoring" | "extracting" | "done" | "failed";
export type Dimension =
  | "TA" | "TR" | "CC" | "LR" | "GRA"
  | "content_points" | "language_accuracy" | "language_richness" | "coherence" | "mechanics";
export type DiffAction = "keep" | "polish" | "rewrite";
export type Category = "collocation" | "sentence_pattern" | "correction_pair";
export type MasteryStatus = "new" | "learning" | "mastered";

export interface EvaluateRequest {
  essay: string;
  task_type: TaskType;
  track?: Track | null;
  prompt?: string;
  min_words?: number | null;
  max_words?: number | null;
}

export interface SentenceAnchor {
  sentence_id: string;
  paragraph_index: number;
  sentence_index: number;
  text: string;
}

export interface PreCheck {
  word_count: number;
  paragraph_count: number;
  sentence_count: number;
  min_words: number;
  max_words: number | null;
  warnings: string[];
}

export interface DimensionScore {
  dimension: Dimension;
  score: number;
  rationale: string;
}

export interface Diagnosis {
  summary: string;
  strengths: string[];
  weaknesses: string[];
  priorities: string[];
}

export interface ErrantEdit {
  tag: string;
  label: string;
  original: string;
  corrected: string;
  start: number;
  end: number;
}

export interface ErrantSummary {
  degraded: boolean;
  tag_counts: Record<string, number>;
  top_weaknesses: string[];
}

export interface ReferenceAnchor {
  id: string;
  prompt_hash: string;
  track: Track;
  sub_type: TaskType;
  target_level: string;
  essay: string;
}

export interface FSRSReviewRequest {
  rating: "Again" | "Hard" | "Good" | "Easy";
}

export interface FSRSReviewResponse {
  id: number;
  fsrs_due_at: string;
  fsrs_state: string;
  fsrs_reps: number;
  fsrs_lapses: number;
}

export interface SentenceDiffItem {
  errant_edits?: ErrantEdit[];
  sentence_id: string;
  action: DiffAction;
  original: string;
  revised: string | null;
  reason: string;
}

export interface ScoringResponse {
  dimensions: DimensionScore[];
  diagnosis: Diagnosis;
  sentence_diffs: SentenceDiffItem[];
}

export interface CorpusCandidate {
  sentence_id: string;
  category: Category;
  text: string;
  usage_note: string;
  example_sentence: string;
  estimated_band?: number | null;
  syllabus_fit?: boolean | null;
  incorrect_text?: string | null;
}

export interface ExtractionResponse {
  items: CorpusCandidate[];
}

export interface ExtractedCorpusItem extends CorpusCandidate {
  normalized_key: string;
  estimated_band: number | null;
  syllabus_fit: boolean | null;
  incorrect_text: string | null;
}

export interface ModelUsage {
  model: string;
  attempts: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  elapsed_ms: number;
}

export interface EvaluationResult {
  anchor_id?: string | null;
  errant_summary?: ErrantSummary;
  submission_id: string;
  track: Track;
  task_type: TaskType;
  pre_check: PreCheck;
  raw_dimensions: DimensionScore[];
  dimensions: DimensionScore[];
  overall_score: number;
  max_score: number;
  grade: string | null;
  diagnosis: Diagnosis;
  sentence_diffs: SentenceDiffItem[];
  corpus_items: ExtractedCorpusItem[];
  scoring_usage: ModelUsage;
  extraction_usage: ModelUsage;
}

export interface SubmissionAccepted {
  id: string;
  status: "pending";
}

export interface Submission {
  id: string;
  status: SubmissionStatus;
  essay: string;
  prompt: string;
  track: Track;
  task_type: TaskType;
  created_at: string;
  updated_at: string;
  result: EvaluationResult | null;
  error: string | null;
}

export interface SubmissionEvent {
  id: string;
  status: SubmissionStatus;
  timestamp: string;
  result: EvaluationResult | null;
  error: string | null;
}

export interface CorpusItem {
  fsrs_card_json?: string | null;
  fsrs_due_at?: string | null;
  fsrs_state?: string;
  fsrs_reps?: number;
  fsrs_lapses?: number;
  id: number;
  track: Track;
  category: Category;
  text: string;
  normalized_key: string;
  mastery_status: MasteryStatus;
  usage_note: string;
  example_sentence: string;
  incorrect_text: string | null;
  occurrence_count: number;
  last_submission_id: string;
  created_at: string;
  updated_at: string;
}

export interface CorpusPage {
  items: CorpusItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface CorpusPatch {
  mastery_status?: MasteryStatus;
  usage_note?: string;
  example_sentence?: string;
}

export interface CorpusFilters {
  track?: Track;
  category?: Category;
  mastery_status?: MasteryStatus;
  q?: string;
  limit?: number;
  offset?: number;
}
