import { ClipboardList, LoaderCircle, ShieldCheck } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { getClaims, getTasks, startClaims, startTasks } from './api';
import type { CheckedClaim, SnapshotCheck, Source, TaskAction } from './api';
import { EvidenceLink } from './decisions';
import { Citation } from './meeting-review';

type SourceNavigation = (id: string, fragment: string) => void;
const DATE = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const DATE_TIME = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });
const ISSUE_LABELS = { missing: 'Нет карточки', overdue: 'Просрочено', stale: 'Давно без обновлений' };
const TASK_SOURCE_KINDS = new Set<Source['kind']>(['note', 'minutes', 'transcript', 'decision', 'correspondence']);
const VERDICTS: Record<CheckedClaim['verdict'], { label: string; tone: string }> = {
  supported: { label: 'Подтверждено', tone: 'confirmed' },
  contradicted: { label: 'Противоречит', tone: 'disputed' },
  insufficient_evidence: { label: 'Недостаточно данных', tone: 'proposed' },
};

function displayDate(value: string) {
  return (value.length === 10 ? DATE : DATE_TIME).format(new Date(value));
}

function useCheck<T extends SnapshotCheck<unknown>>(key: string, read: ((signal: AbortSignal) => Promise<T>) | null, start: () => Promise<T>) {
  const [saved, setSaved] = useState<{ key: string; view: T } | null>(null);
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const view = saved?.key === key ? saved.view : null;
  const problem = failure?.key === key ? failure.message : '';

  function report(error: unknown) {
    setFailure({ key, message: error instanceof Error ? error.message : 'Проверка сейчас недоступна.' });
  }

  useEffect(() => {
    if (!read) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const readCheck = read;
    async function poll() {
      try {
        const result = await readCheck(controller.signal);
        if (controller.signal.aborted) return;
        setSaved({ key, view: result });
        if (result.status === 'queued' || result.status === 'running') timer = setTimeout(poll, 1400);
      } catch (error) {
        if (!controller.signal.aborted) report(error);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [key, read, refresh]);

  async function run() {
    setStarting(key);
    setFailure(null);
    try {
      setSaved({ key, view: await start() });
      setRefresh((stamp) => stamp + 1);
    } catch (error) { report(error); }
    finally { setStarting(null); }
  }

  const busy = starting === key || view?.status === 'queued' || view?.status === 'running';
  const reload = () => { setFailure(null); setRefresh((stamp) => stamp + 1); };
  return { view, busy, problem, run, reload };
}

function CheckStatus({ busy, failed, outdated, partial, problem, reload }: {
  busy: boolean; failed: boolean; outdated: boolean; partial: boolean; problem: string; reload: () => void;
}) {
  return <>
    {busy && <div className="decision-notice" role="status"><LoaderCircle className="spin" size={17} />Сверяем источники…</div>}
    {failed && <div className="alert" role="alert">Проверка завершилась ошибкой. Её можно запустить снова.</div>}
    {outdated && <div className="decision-notice">Показана последняя готовая проверка. В проекте есть новые источники.</div>}
    {partial && <div className="decision-notice">Длинные источники проверены частично.</div>}
    {problem && <div className="alert" role="alert">{problem} <button className="text-button" onClick={reload}>Обновить статус</button></div>}
  </>;
}

function TaskCard({ task, projectId, onSource }: { task: TaskAction; projectId: string; onSource: SourceNavigation }) {
  return <article className="panel project-check-card" id={`task-${task.id}`} data-task-id={task.card?.task_id}>
    <div className="project-check-tags">
      {task.issues.map((issue) => <span className={`decision-status ${issue === 'overdue' ? 'disputed' : 'proposed'}`} key={issue}>{ISSUE_LABELS[issue]}</span>)}
      {!task.issues.length && task.card && <span className="decision-status confirmed">{task.card.status === 'done' ? 'Выполнено' : 'Есть карточка'}</span>}
    </div>
    <div className="check-evidence-grid">
      <div>
        <p className="check-evidence-label">Поручение</p>
        <h3>{task.action}</h3>
        {(task.assignee || task.due_quote) && <dl className="task-details">
          {task.assignee && <div><dt>Исполнитель</dt><dd>{task.assignee}</dd></div>}
          {task.due_quote && <div><dt>Срок</dt><dd>{task.due_quote}</dd></div>}
        </dl>}
        <Citation projectId={projectId} evidence={task.evidence} onSource={onSource} />
        {task.mentions.length > 0 && <div className="task-mentions">
          <p className="check-evidence-label">Другие упоминания</p>
          <ul>{task.mentions.map((mention) => <li key={`${mention.document_id}-${mention.line_from}-${mention.line_to}`}>
            <EvidenceLink projectId={projectId} evidence={mention} onSource={onSource} />
          </li>)}</ul>
        </div>}
      </div>
      {task.card && <div className="check-record">
        <p className="check-evidence-label">Карточка {task.card.task_id} · {task.card.status === 'done' ? 'Выполнена' : 'Открыта'}</p>
        <h4>{task.card.title}</h4>
        <dl>{task.card.assignee && <div><dt>Исполнитель</dt><dd>{task.card.assignee}</dd></div>}
          {task.card.due_at && <div><dt>Срок</dt><dd>{displayDate(task.card.due_at)}</dd></div>}
          {task.card.updated_at && <div><dt>Обновление</dt><dd>{displayDate(task.card.updated_at)}</dd></div>}
        </dl>
        <Citation projectId={projectId} evidence={task.card.evidence} onSource={onSource} />
      </div>}
    </div>
  </article>;
}

export function Tasks({ projectId, sources, onSource }: { projectId: string; sources: Source[]; onSource: SourceNavigation }) {
  const read = useCallback((signal: AbortSignal) => getTasks(projectId, signal), [projectId]);
  const start = () => startTasks(projectId);
  const { view, busy, problem, run, reload } = useCheck(`${projectId}-${sources.length}`, read, start);
  const actions = view?.result?.actions ?? [];
  const marked = actions.filter((action) => action.issues.length);
  const registry = view?.registry_name ?? sources.find((source) => source.kind === 'task_register')?.name;
  const canCollect = sources.some((source) => TASK_SOURCE_KINDS.has(source.kind));
  const result = view?.result;
  useEffect(() => {
    const target = window.location.hash.slice(1);
    if (result && target.startsWith('task-')) document.getElementById(target)?.scrollIntoView({ block: 'center' });
  }, [result]);
  const actionLabel = registry ? (view?.status === 'complete' && result?.registry_name ? 'Обновить сверку' : 'Сверить поручения')
    : view?.status === 'complete' ? 'Обновить список' : 'Собрать поручения';
  return <section className="meeting-review" aria-labelledby="tasks-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ClipboardList size={22} /></span><div>
      <h2 id="tasks-heading">Поручения</h2><p>{registry ? `Реестр · ${registry}` : 'Поручения и ссылки на их упоминания в источниках проекта.'}</p>
    </div></div>{canCollect && (!result || busy || view?.outdated || view?.status === 'failed' || problem) && <button className="button primary" onClick={run} disabled={busy || (!view && !problem)}>{actionLabel}</button>}</div>
    <CheckStatus busy={busy} failed={view?.status === 'failed'} outdated={Boolean(view?.outdated)} partial={Boolean(view?.result?.partial)} problem={problem} reload={reload} />
    {!canCollect && <div className="panel decision-empty">Добавьте расшифровку, заметку, протокол, решение или переписку.</div>}
    {result?.registry_name && <p className="check-summary">Сверка с {result.registry_name} · {displayDate(result.checked_at)} · {marked.length} из {actions.length} поручений требуют внимания</p>}
    {result && !result.registry_name && <p className="check-summary">Найдено поручений: {actions.length}. Для сверки с карточками добавьте CSV с типом «Реестр задач».</p>}
    {view?.status === 'complete' && !actions.length && <div className="panel decision-empty">В источниках проекта не найдено явно выданных поручений.</div>}
    {[...marked, ...actions.filter((action) => !action.issues.length)].map((task) => <TaskCard key={task.id} task={task} projectId={projectId} onSource={onSource} />)}
  </section>;
}

export function Claims({ projectId, sources, onSource }: { projectId: string; sources: Source[]; onSource: SourceNavigation }) {
  const [transcriptId, setTranscriptId] = useState('');
  const transcripts = sources.filter((source) => source.kind === 'transcript');
  const selected = transcripts.find((source) => source.id === transcriptId) ?? transcripts[0];
  const id = selected?.id ?? '';
  const read = useCallback((signal: AbortSignal) => getClaims(projectId, id, signal), [projectId, id]);
  const start = () => startClaims(projectId, id);
  const { view, busy, problem, run, reload } = useCheck(`${projectId}-${id}-${sources.length}`, id ? read : null, start);
  return <section className="meeting-review" aria-labelledby="claims-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ShieldCheck size={22} /></span><div>
      <h2 id="claims-heading">Утверждения</h2><p>Проверка фактов из расшифровки по документам проекта.</p>
    </div></div></div>
    {id ? <div className="check-toolbar"><div className="review-picker"><label htmlFor="claim-transcript">Расшифровка</label>
      <select id="claim-transcript" value={id} onChange={(event) => setTranscriptId(event.target.value)}>
        {transcripts.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
      </select>
    </div><button className="button primary" onClick={run} disabled={busy || (!view && !problem) || (view?.status === 'complete' && !view.outdated && !problem)}>{view?.status === 'complete' ? 'Обновить проверку' : 'Проверить утверждения'}</button></div>
    : <div className="panel decision-empty">Добавьте расшифровку, которую хотите проверить.</div>}
    <CheckStatus busy={busy} failed={view?.status === 'failed'} outdated={Boolean(view?.outdated)} partial={Boolean(view?.result?.partial)} problem={problem} reload={reload} />
    {view?.status === 'complete' && view.result?.claims.length === 0 && <div className="panel decision-empty">В расшифровке нет утверждений для сверки с документами.</div>}
    {view?.result?.claims.map((claim) => {
      const verdict = VERDICTS[claim.verdict];
      return <article className="panel project-check-card" data-verdict={claim.verdict} key={`${claim.evidence.line_from}-${claim.assertion}`}>
        <div className="project-check-tags"><span className={`decision-status ${verdict.tone}`}>{verdict.label}</span></div>
        <h3>{claim.assertion}</h3><p className="check-detail">{claim.explanation}</p>
        <div className="check-evidence-grid"><div><p className="check-evidence-label">Исходная реплика</p><Citation projectId={projectId} evidence={claim.evidence} onSource={onSource} /></div>
          {claim.related.length > 0 && <div className="check-record"><p className="check-evidence-label">Документы проверки</p>
            {claim.related.map((evidence) => <Citation key={`${evidence.document_id}-${evidence.line_from}`} projectId={projectId} evidence={evidence} onSource={onSource} />)}
          </div>}
        </div>
      </article>;
    })}
  </section>;
}
