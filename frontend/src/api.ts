export interface Project {
  id: string;
  title: string;
  created_at: string;
  demo_package: string | null;
  demo_version: string | null;
  generation: number;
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
  claim_marks?: SourceDetail['task_marks'];
  question_marks?: SourceDetail['task_marks'];
  boards_pending?: boolean;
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
  source_uploaded_at?: string | null;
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
  evidence: Evidence | null;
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
  state: TaskState;
  member_id: string | null;
  member_name: string | null;
  due_on: string | null;
  overdue: boolean;
  origin: 'source' | 'source_finding' | 'question';
  created_at: string | null;
  source_uploaded_at: string | null;
  requires_review?: boolean;
}

export type TaskState = 'new' | 'in_progress' | 'done' | 'cancelled';

export interface Member {
  id: string;
  name: string;
  joined: boolean;
  invited: boolean;
}

export interface Invitation extends Member {
  token: string;
}

export interface AssignedTask {
  id: string;
  project: string;
  action: string;
  state: TaskState;
  due_on: string | null;
  overdue: boolean;
  created_at: string | null;
  source_uploaded_at: string | null;
  requires_review?: boolean;
}

export interface ProjectRun {
  id: string;
  step: string;
  status: Status;
  attempts: number;
  created_at: string;
  finished_at: string | null;
  overdue_count: number | null;
  source_name: string | null;
  invalidated_reviews: number | null;
}

export type TasksView = SnapshotCheck<{
  actions: TaskAction[];
  registry_name: string | null;
  checked_at: string;
  partial: boolean;
}> & { registry_name: string | null };

export interface QuestionAnswer {
  text: string;
  evidence: Evidence | null;
  confirmed_at: string | null;
}

export interface ProjectQuestion {
  id: string;
  question: string;
  state: 'open' | 'waiting' | 'closed';
  task_id: string | null;
  mentions: Evidence[];
  suggested_answer: QuestionAnswer | null;
  confirmed_answer: QuestionAnswer | null;
  created_at: string | null;
  source_uploaded_at: string | null;
  requires_review?: boolean;
}

export interface SourceDeletion {
  id: string;
  rebuilds: { id: string; step: string }[];
  invalidated_reviews: number;
}

export type QuestionsView = SnapshotCheck<{ questions: ProjectQuestion[]; partial: boolean }> & { tasks: TasksView['result'] };

export interface CheckedClaim {
  assertion: string;
  verdict: 'supported' | 'contradicted' | 'insufficient_evidence';
  explanation: string;
  evidence: Evidence;
  related: Evidence[];
}

export type ClaimsView = SnapshotCheck<{ claims: CheckedClaim[]; partial: boolean }>;

export interface BoardClaim extends CheckedClaim {
  id: string;
  stated_on: string | null;
  mentions: Evidence[];
  mention_dates: Record<string, string | null>;
  history: {
    run_id: string;
    checked_at: string;
    verdict: CheckedClaim['verdict'];
    explanation: string;
    evidence: Evidence[];
  }[];
}

export type ClaimBoard = SnapshotCheck<{ claims: BoardClaim[]; partial: boolean; unchecked?: Evidence[] }>;

export interface MinutesSummary {
  id: string;
  transcript_id: string;
  draft_document_id: string | null;
  created_at: string;
}

export interface MinutesListItem extends MinutesSummary {
  meeting_date: string | null;
  status: 'processing' | 'review' | 'ready' | 'approved' | 'empty' | 'failed';
}

export type MinutesDecision = 'accepted' | 'rejected';

export interface MinutesView extends MinutesSummary {
  version: number;
  draft: string[] | null;
  generation: { id: string; status: Status; failure: string | null } | null;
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
  finalized_at: string | null;
}

export type PublishedCitation = Omit<Evidence, 'document_id'>;

export interface PublishedMinutes {
  finalized_at: string;
  meeting_date: string | null;
  version: number;
  lines: { number: number; text: string; citation: PublishedCitation | null }[];
}

export interface MinutesDelivery {
  minutes: PublishedMinutes;
  share_active: boolean;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (typeof body?.detail === 'string') throw new Error(body.detail);
    if (response.status === 413) throw new Error('Файл слишком большой для загрузки.');
    throw new Error('Не удалось выполнить запрос. Попробуйте ещё раз.');
  }
  if (response.status === 204) return undefined as T;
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

export function resetDemo(project: Project) {
  return request<Project>(`/projects/${project.id}/demo-reset`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ generation: project.generation }),
  });
}

export function addDemoMaterial(projectId: string, kind: 'transcript' | 'minutes_draft') {
  return request<Source>(`/projects/${projectId}/demo-materials/${kind}`, { method: 'POST' });
}

export function deleteSource(projectId: string, sourceId: string) {
  return request<SourceDeletion>(`/projects/${projectId}/documents/${sourceId}`, { method: 'DELETE' });
}

export function getDecisionHistory(projectId: string, signal?: AbortSignal) {
  return request<DecisionHistoryView>(`/projects/${projectId}/decisions`, { signal });
}

export function retryDecisionHistory(projectId: string) {
  return request<DecisionHistoryView>(`/projects/${projectId}/decisions`, { method: 'POST' });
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

export function getQuestions(projectId: string, signal?: AbortSignal) {
  return request<QuestionsView>(`/projects/${projectId}/questions`, { signal });
}

export function startQuestions(projectId: string) {
  return request<QuestionsView>(`/projects/${projectId}/questions`, { method: 'POST' });
}

export function setQuestionTask(projectId: string, questionId: string, data: { task_id?: string; title?: string }) {
  return request<QuestionsView>(`/projects/${projectId}/questions/${questionId}/task`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  });
}

export function confirmQuestion(projectId: string, questionId: string, data: { text?: string; suggestion?: QuestionAnswer }) {
  return request<QuestionsView>(`/projects/${projectId}/questions/${questionId}/confirm`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  });
}

export function startTasks(projectId: string) {
  return request<TasksView>(`/projects/${projectId}/tasks`, { method: 'POST' });
}

export function updateTask(projectId: string, taskId: string, change: { state?: TaskState; member_id?: string | null }) {
  return request<TasksView>(`/projects/${projectId}/tasks/${taskId}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change),
  });
}

export function getTeam(projectId: string, signal?: AbortSignal) {
  return request<Member[]>(`/projects/${projectId}/team`, { signal });
}

export function addMember(projectId: string, name: string) {
  return request<Invitation>(`/projects/${projectId}/team`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
  });
}

export function renewInvitation(projectId: string, memberId: string) {
  return request<Invitation>(`/projects/${projectId}/team/${memberId}/invitation`, { method: 'POST' });
}

export function acceptInvitation(token: string) {
  return request<Member>('/team/accept', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }),
  });
}

export function getMyTasks(signal?: AbortSignal) {
  return request<AssignedTask[]>('/my-tasks', { signal });
}

export function getClaimBoard(projectId: string, signal?: AbortSignal) {
  return request<ClaimBoard>(`/projects/${projectId}/claim-board`, { signal });
}

export function getProjectRuns(projectId: string, signal?: AbortSignal) {
  return request<ProjectRun[]>(`/projects/${projectId}/runs`, { signal });
}

export function startClaimBoard(projectId: string) {
  return request<ClaimBoard>(`/projects/${projectId}/claim-board`, { method: 'POST' });
}

export function getClaims(projectId: string, transcriptId: string, signal?: AbortSignal) {
  return request<ClaimsView>(`/projects/${projectId}/claims?transcript_id=${encodeURIComponent(transcriptId)}`, { signal });
}

export function startClaims(projectId: string, transcriptId: string) {
  return request<ClaimsView>(`/projects/${projectId}/claims?transcript_id=${encodeURIComponent(transcriptId)}`, { method: 'POST' });
}

export function getMinutesReviews(projectId: string, signal?: AbortSignal) {
  return request<MinutesListItem[]>(`/projects/${projectId}/minutes`, { signal });
}

export function getMinutes(projectId: string, reviewId: string, signal?: AbortSignal) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}`, { signal });
}

export function retryMinutesGeneration(projectId: string, reviewId: string) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}/retry-generation`, { method: 'POST' });
}

export function startMinutesBatch(projectId: string, items: {
  transcript_id: string; draft_document_id: string | null; use_source_as_transcript: boolean;
}[]) {
  return request<MinutesSummary[]>(`/projects/${projectId}/minutes/batch`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items }),
  });
}

export function voteMinutes(projectId: string, reviewId: string, index: number, decision: MinutesDecision, version: number) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}/changes/${index}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, version }),
  });
}

export function finalizeMinutes(projectId: string, reviewId: string, version: number) {
  return request<MinutesView>(`/projects/${projectId}/minutes/${reviewId}/finalize`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ version }),
  });
}

export function getMinutesDelivery(projectId: string, reviewId: string, signal?: AbortSignal) {
  return request<MinutesDelivery>(`/projects/${projectId}/minutes/${reviewId}/delivery`, { signal });
}

export function issueMinutesShare(projectId: string, reviewId: string) {
  return request<{ token: string }>(`/projects/${projectId}/minutes/${reviewId}/share`, { method: 'POST' });
}

export function revokeMinutesShare(projectId: string, reviewId: string) {
  return request<void>(`/projects/${projectId}/minutes/${reviewId}/share`, { method: 'DELETE' });
}

export function getSharedMinutes(token: string, signal: AbortSignal) {
  return request<PublishedMinutes>('/public/minutes', {
    credentials: 'omit', headers: { Authorization: `Bearer ${token}` }, signal,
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
