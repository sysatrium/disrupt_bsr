export interface Project {
  id: string;
  title: string;
  created_at: string;
  demo_package: string | null;
  demo_version: string | null;
}

export type Status = 'queued' | 'running' | 'complete' | 'failed';
export type SourceKind = 'note' | 'document' | 'minutes' | 'transcript' | 'decision' | 'correspondence' | 'task_register' | 'minutes_draft';

export interface Source {
  id: string;
  name: string;
  created_at: string;
  status: Status;
  kind: SourceKind;
  meeting_date: string | null;
}

export interface Finding {
  kind: 'decision' | 'action' | 'question' | 'fact';
  text: string;
  quote: string;
  line_from: number;
  line_to: number;
}

export interface SourceDetail extends Source {
  content: string;
  run_id: string;
  model: string | null;
  failure: string | null;
  result: { findings: Finding[]; partial?: boolean } | null;
  finished_at: string | null;
  task_marks?: { action_id: string; title: string; line_from: number; line_to: number }[];
}

export interface Evidence {
  document_id: string;
  document_name: string;
  line_from: number;
  line_to: number;
  quote: string;
}

export interface DecisionEvent {
  statement: string;
  status: 'confirmed' | 'proposed' | 'disputed';
  date: string | null;
  people: string[];
  evidence: Evidence;
}

export interface DecisionHistoryView {
  status: Status | 'idle';
  from_previous_snapshot: boolean;
  history: { partial: boolean; topics: { title: string; current: DecisionEvent | null; events: DecisionEvent[] }[] } | null;
}

export interface RepeatMention {
  date: string | null;
  evidence: Evidence;
}

export interface RepeatView {
  run_id: string | null;
  status: Status | 'idle';
  outdated: boolean;
  result: { partial: boolean; topics: {
    question: string;
    mentions: RepeatMention[];
    answer: (RepeatMention & { answer: string }) | null;
  }[] } | null;
}

export interface SnapshotCheck<T> {
  run_id: string | null;
  status: Status | 'idle';
  result: T | null;
  outdated: boolean;
}

export interface TaskAction {
  id: string;
  action: string;
  assignee: string | null;
  due_quote: string | null;
  date: string | null;
  evidence: Evidence;
  mentions: Evidence[];
  card: {
    task_id: string;
    title: string;
    status: 'open' | 'done';
    assignee: string | null;
    due_at: string | null;
    updated_at: string | null;
    row: number;
    evidence: Evidence;
  } | null;
  issues: ('missing' | 'overdue' | 'stale')[];
}

export type TasksView = SnapshotCheck<{
  actions: TaskAction[];
  registry_name: string | null;
  checked_at: string;
  partial: boolean;
}> & { registry_name: string | null };

export interface CheckedClaim {
  assertion: string;
  verdict: 'supported' | 'contradicted' | 'insufficient_evidence';
  explanation: string;
  evidence: Evidence;
  related: Evidence[];
}

export type ClaimsView = SnapshotCheck<{ claims: CheckedClaim[]; partial: boolean }>;

export interface MinutesSummary {
  id: string;
  transcript_id: string;
  draft_document_id: string | null;
  created_at: string;
}

export type MinutesDecision = 'accepted' | 'rejected';

export interface MinutesView extends MinutesSummary {
  version: number;
  draft: string[] | null;
  generation: { id: string; status: Status } | null;
  check: { id: string; status: Status | 'waiting' | 'skipped' };
  generated: { lines: { text: string; evidence: Evidence }[] } | null;
  changes: {
    target_line: number | null;
    original: string | null;
    replacement: string;
    kind: 'decision' | 'assignee' | 'deadline' | 'condition' | 'action' | 'other';
    reason: string;
    evidence: Evidence;
  }[];
  actions: { change_index: number; decision: MinutesDecision; version: number; created_at: string }[];
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (typeof body?.detail === 'string') throw new Error(body.detail);
    if (response.status === 413) throw new Error('Файл слишком большой для загрузки.');
    throw new Error('Не удалось выполнить запрос. Попробуйте ещё раз.');
  }
  return response.json();
}

export function getProjects(signal?: AbortSignal) {
  return request<Project[]>('/projects', { signal });
}

export function createProject(title: string) {
  return request<Project>('/projects', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
  });
}

export function startDemo(requestKey: string) {
  return request<Project>('/projects/demo', { method: 'POST', headers: { 'Idempotency-Key': requestKey } });
}

export function addDemoMaterial(projectId: string, kind: 'transcript' | 'minutes_draft') {
  return request<Source>(`/projects/${projectId}/demo-materials/${kind}`, { method: 'POST' });
}

export function getDecisionHistory(projectId: string, signal?: AbortSignal) {
  return request<DecisionHistoryView>(`/projects/${projectId}/decisions`, { signal });
}

export function getRepeats(projectId: string, signal?: AbortSignal) {
  return request<RepeatView>(`/projects/${projectId}/repeats`, { signal });
}

export function startRepeats(projectId: string) {
  return request<RepeatView>(`/projects/${projectId}/repeats`, { method: 'POST' });
}

export function getTasks(projectId: string, signal?: AbortSignal) {
  return request<TasksView>(`/projects/${projectId}/tasks`, { signal });
}

export function startTasks(projectId: string) {
  return request<TasksView>(`/projects/${projectId}/tasks`, { method: 'POST' });
}

export function getClaims(projectId: string, transcriptId: string, signal?: AbortSignal) {
  return request<ClaimsView>(`/projects/${projectId}/claims?transcript_id=${encodeURIComponent(transcriptId)}`, { signal });
}

export function startClaims(projectId: string, transcriptId: string) {
  return request<ClaimsView>(`/projects/${projectId}/claims?transcript_id=${encodeURIComponent(transcriptId)}`, { method: 'POST' });
}

export function getMinutesReviews(projectId: string, signal?: AbortSignal) {
  return request<MinutesSummary[]>(`/projects/${projectId}/minutes`, { signal });
}

export function getMinutes(projectId: string, reviewId: string, signal?: AbortSignal) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}`, { signal });
}

export function startMinutes(projectId: string, transcriptId: string, draftId?: string) {
  return request<MinutesView>(`/projects/${projectId}/minutes`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ transcript_id: transcriptId, draft_document_id: draftId || null }),
  });
}

export function voteMinutes(projectId: string, reviewId: string, index: number, decision: MinutesDecision, version: number) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}/changes/${index}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, version }),
  });
}

function sourcePath(projectId: string, sourceId?: string) {
  const path = `/projects/${projectId}/documents`;
  return sourceId ? `${path}/${sourceId}` : path;
}

export function getSources(projectId: string, signal?: AbortSignal) {
  return request<Source[]>(sourcePath(projectId), { signal });
}

export function getSource(projectId: string, sourceId: string, signal?: AbortSignal) {
  return request<SourceDetail>(sourcePath(projectId, sourceId), { signal });
}

export function uploadSource(projectId: string, file: File, uploadKey: string, kind: SourceKind, meetingDate: string) {
  const query = new URLSearchParams({ name: file.name, kind });
  if (meetingDate) query.set('meeting_date', meetingDate);
  return request<Source>(`${sourcePath(projectId)}?${query}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'Idempotency-Key': uploadKey }, body: file,
  });
}
