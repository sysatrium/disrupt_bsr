export interface Project {
  id: string;
  title: string;
  created_at: string;
}

export type Status = 'queued' | 'running' | 'complete' | 'failed';

export interface Source {
  id: string;
  name: string;
  created_at: string;
  status: Status;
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
  result: { findings: Finding[] } | null;
  finished_at: string | null;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 413) throw new Error('Файл должен быть не больше 32 КБ и 400 строк.');
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'Не удалось выполнить запрос. Попробуйте ещё раз.');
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

export function uploadSource(projectId: string, file: File, uploadKey: string) {
  return request<Source>(`${sourcePath(projectId)}?name=${encodeURIComponent(file.name)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'Idempotency-Key': uploadKey }, body: file,
  });
}
