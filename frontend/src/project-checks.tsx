import { ClipboardList, LoaderCircle, ShieldCheck } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { getClaimBoard, getTasks, getTeam, startClaimBoard, startTasks, updateTask } from './api';
import type { BoardClaim, CheckedClaim, Member, SnapshotCheck, Source, TaskAction, TaskState } from './api';
import { EvidenceLink } from './decisions';
import { Citation } from './meeting-review';
import { BoardSortField, CreationDate, compareBoardDates } from './board-dates';
import type { BoardSort } from './board-dates';

type SourceNavigation = (id: string, fragment: string) => void;
const DATE = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const DATE_TIME = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });
const ISSUE_LABELS = { missing: 'Нет карточки в CSV', overdue: 'Просрочено по CSV', stale: 'Давно без обновлений в CSV' };
export const TASK_SOURCE_KINDS = new Set<Source['kind']>(['note', 'document', 'minutes', 'transcript', 'decision', 'correspondence']);
const VERDICTS: Record<CheckedClaim['verdict'], { label: string; tone: string }> = {
  supported: { label: 'Подтверждено', tone: 'confirmed' },
  contradicted: { label: 'Противоречит', tone: 'disputed' },
  insufficient_evidence: { label: 'Недостаточно данных', tone: 'proposed' },
};
export const TASK_STATES: Record<TaskState, string> = { new: 'Новое', in_progress: 'В работе', done: 'Выполнено', cancelled: 'Отменено' };
const VERDICT_ORDER: CheckedClaim['verdict'][] = ['contradicted', 'insufficient_evidence', 'supported'];

export function displayDate(value: string) {
  return (value.length === 10 ? DATE : DATE_TIME).format(new Date(value));
}

export function useCheck<T extends SnapshotCheck<unknown>>(key: string, read: ((signal: AbortSignal) => Promise<T>) | null, start: () => Promise<T>) {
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
        setFailure(null);
        timer = setTimeout(poll, result.status === 'queued' || result.status === 'running' ? 1400 : 8000);
      } catch (error) {
        if (!controller.signal.aborted) { report(error); timer = setTimeout(poll, 8000); }
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [key, read, refresh]);

  async function run() {
    setStarting(key);
    setFailure(null);
    try {
      applyView(await start());
    } catch (error) { report(error); }
    finally { setStarting(null); }
  }

  const busy = starting === key || view?.status === 'queued' || view?.status === 'running';
  const reload = () => { setFailure(null); setRefresh((stamp) => stamp + 1); };
  function applyView(next: T) { setSaved({ key, view: next }); reload(); }
  return { view, busy, problem, run, reload, applyView };
}

export function CheckStatus({ busy, failed, outdated, partial, problem, reload }: {
  busy: boolean; failed: boolean; outdated: boolean; partial: boolean; problem: string; reload: () => void;
}) {
  return <>
    {busy && <div className="decision-notice" role="status"><LoaderCircle className="spin" size={17} />Сверяем источники…</div>}
    {failed && <div className="alert" role="alert">Проверка завершилась ошибкой. Её можно запустить снова.</div>}
    {outdated && <div className="decision-notice">Показана последняя готовая проверка. В проекте есть новые источники.</div>}
    {partial && <div className="decision-notice">Проверка завершилась частично. Показаны результаты с проверенными цитатами.</div>}
    {problem && <div className="alert" role="alert">{problem} <button className="text-button" onClick={reload}>Обновить статус</button></div>}
  </>;
}

function TaskCard({ task, projectId, onSource, members, onChange }: {
  task: TaskAction; projectId: string; onSource: SourceNavigation; members: Member[];
  onChange: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  async function change(values: { state?: TaskState; member_id?: string | null }) {
    setSaving(true);
    setProblem('');
    try { await updateTask(projectId, task.id, values); onChange(); }
    catch (error) { setProblem(error instanceof Error ? error.message : 'Изменение не сохранено.'); }
    finally { setSaving(false); }
  }
  return <article className="panel project-check-card" id={`task-${task.id}`} data-task-id={task.card?.task_id}>
    <div className="project-check-tags">
      <CreationDate item={task} />
      <span className={`decision-status ${task.state === 'done' ? 'confirmed' : 'proposed'}`}>{TASK_STATES[task.state]}</span>
      {task.requires_review && <span className="decision-status disputed">Требует проверки</span>}
      {task.overdue && <span className="decision-status disputed">Просрочено</span>}
      {task.issues.map((issue) => <span className={`decision-status ${issue === 'overdue' ? 'disputed' : 'proposed'}`} key={issue}>{ISSUE_LABELS[issue]}</span>)}
      {!task.issues.length && task.card && <span className="decision-status confirmed">Есть карточка CSV</span>}
    </div>
    <div className="check-evidence-grid">
      <div>
        <p className="check-evidence-label">Поручение</p>
        <h3>{task.action}</h3>
        {(task.assignee || task.due_quote) && <dl className="task-details">
          {task.assignee && <div><dt>Исполнитель в источнике</dt><dd>{task.assignee}</dd></div>}
          {task.due_quote && <div><dt>Срок</dt><dd>{task.due_quote}</dd></div>}
        </dl>}
        {task.evidence && <Citation projectId={projectId} evidence={task.evidence} onSource={onSource} />}
        {task.requires_review && <p className="check-detail">Источник поручения удалён.</p>}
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
    <div className="board-filters task-controls">
      <label>Статус<select value={task.state} disabled={saving} onChange={(event) => void change({ state: event.target.value as TaskState })}>
        {Object.entries(TASK_STATES).map(([state, label]) => <option key={state} value={state}>{label}</option>)}
      </select></label>
      <label>Назначить участника<select value={task.member_id ?? ''} disabled={saving || !members.length}
        onChange={(event) => void change({ member_id: event.target.value || null })}>
        <option value="">{members.length ? 'Без назначения' : 'Добавьте команду в настройках'}</option>
        {members.map((member) => <option key={member.id} value={member.id}>{member.name}</option>)}
      </select></label>
    </div>
    {problem && <p className="alert" role="alert">{problem}</p>}
  </article>;
}

export function Tasks({ projectId, sources, onSource }: { projectId: string; sources: Source[]; onSource: SourceNavigation }) {
  const read = useCallback((signal: AbortSignal) => getTasks(projectId, signal), [projectId]);
  const start = () => startTasks(projectId);
  const { view, busy, problem, run, reload } = useCheck(`${projectId}-${sources.length}`, read, start);
  const [members, setMembers] = useState<Member[]>([]);
  const [teamProblem, setTeamProblem] = useState('');
  const [state, setState] = useState(() => new URLSearchParams(location.search).has('source') ? 'all' : 'open');
  const [memberId, setMemberId] = useState('all');
  const [due, setDue] = useState('all');
  const [sort, setSort] = useState<BoardSort>('newest');
  const [sourceFilter, setSourceFilter] = useState(() => new URLSearchParams(location.search).get('source') ?? 'all');
  const actions = view?.result?.actions ?? [];
  const sourcesWithTasks = new Set(actions.flatMap((action) => [action.evidence, ...action.mentions].flatMap((item) => item ? [item.document_id] : [])));
  const mentionedAssignees = [...new Set(actions.flatMap((action) => !action.member_id && action.assignee ? [action.assignee] : []))]
    .sort((left, right) => left.localeCompare(right, 'ru'));
  const target = window.location.hash.slice(1);
  const visible = actions.filter((action) => {
    if (target === `task-${action.id}`) return true;
    const stateMatches = state === 'all' || (state === 'open' ? ['new', 'in_progress'].includes(action.state) : action.state === state);
    const assigneeMatches = memberId === 'all' || (memberId === 'unassigned' && !action.member_id)
      || action.member_id === memberId || (!action.member_id && memberId === `source:${action.assignee}`);
    const dueMatches = due === 'all' || (due === 'overdue' ? action.overdue : Boolean(action.due_on) === (due === 'dated'));
    const sourceMatches = sourceFilter === 'all' || [action.evidence, ...action.mentions].some((item) => item?.document_id === sourceFilter);
    return stateMatches && assigneeMatches && dueMatches && sourceMatches;
  }).sort((left, right) => compareBoardDates(left, right, sort) ||
    Number(right.origin === 'question') - Number(left.origin === 'question') || left.id.localeCompare(right.id));
  const marked = actions.filter((action) => action.issues.length || action.overdue);
  const registry = view?.registry_name ?? sources.find((source) => source.kind === 'task_register')?.name;
  const canCollect = sources.some((source) => TASK_SOURCE_KINDS.has(source.kind));
  const result = view?.result;
  useEffect(() => {
    const target = window.location.hash.slice(1);
    if (result && target.startsWith('task-')) document.getElementById(target)?.scrollIntoView({ block: 'center' });
  }, [result]);
  useEffect(() => {
    const controller = new AbortController();
    getTeam(projectId, controller.signal).then(setMembers).catch((error) => {
      if (!controller.signal.aborted) setTeamProblem(error instanceof Error ? error.message : 'Команда недоступна.');
    });
    return () => controller.abort();
  }, [projectId]);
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
    {teamProblem && <p className="alert" role="alert">{teamProblem}</p>}
    {view?.status === 'complete' && !actions.length && <div className="panel decision-empty">В источниках проекта не найдено явно выданных поручений.</div>}
    {actions.length > 0 && <div className="board-filters" aria-label="Фильтры поручений">
      <BoardSortField sort={sort} onChange={setSort} />
      <label>Статус<select value={state} onChange={(event) => setState(event.target.value)}>
        <option value="open">Открытые</option><option value="all">Все статусы</option>
        {Object.entries(TASK_STATES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>Исполнитель<select value={memberId} onChange={(event) => setMemberId(event.target.value)}>
        <option value="all">Все исполнители</option><option value="unassigned">Без назначения</option>
        {members.map((member) => <option key={member.id} value={member.id}>{member.name}</option>)}
        {mentionedAssignees.map((name) => <option key={name} value={`source:${name}`}>{name} (из источника)</option>)}
      </select></label>
      <label>Срок<select value={due} onChange={(event) => setDue(event.target.value)}>
        <option value="all">Любой срок</option><option value="overdue">Просрочено</option>
        <option value="dated">Есть дата</option><option value="undated">Без даты</option>
      </select></label>
      <label>Источник<select value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)}>
        <option value="all">Все источники</option>
        {sources.filter((source) => sourcesWithTasks.has(source.id) || source.id === sourceFilter)
          .map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
      </select></label>
    </div>}
    {actions.length > 0 && visible.length === 0 && <div className="panel decision-empty">По выбранным фильтрам поручений нет.</div>}
    {visible.map((task) => <TaskCard key={task.id} task={task} projectId={projectId} onSource={onSource}
      members={members} onChange={reload} />)}
  </section>;
}
function ClaimCard({ claim, projectId, onSource }: { claim: BoardClaim; projectId: string; onSource: SourceNavigation }) {
  const verdict = VERDICTS[claim.verdict];
  return <article className="panel project-check-card" id={`claim-${claim.id}`} data-verdict={claim.verdict}>
    <div className="project-check-tags"><span className={`decision-status ${verdict.tone}`}>{verdict.label}</span>
      {claim.stated_on && <span className="check-summary">{displayDate(claim.stated_on)}</span>}
    </div>
    <h3>{claim.assertion}</h3><p className="check-detail">{claim.explanation}</p>
    <div className="check-evidence-grid">
      <div><p className="check-evidence-label">Утверждение в источнике</p>
        <Citation projectId={projectId} evidence={claim.evidence} onSource={onSource} />
        {claim.mentions.length > 0 && <div className="task-mentions"><p className="check-evidence-label">Другие упоминания</p>
          <ul>{claim.mentions.map((evidence) => <li key={`${evidence.document_id}-${evidence.line_from}-${evidence.line_to}`}>
            <EvidenceLink projectId={projectId} evidence={evidence} onSource={onSource} />
          </li>)}</ul></div>}
      </div>
      {claim.related.length > 0 && <div className="check-record"><p className="check-evidence-label">Документы проверки</p>
        {claim.related.map((evidence) => <Citation key={`${evidence.document_id}-${evidence.line_from}-${evidence.line_to}`}
          projectId={projectId} evidence={evidence} onSource={onSource} />)}
      </div>}
    </div>
    <details className="claim-history"><summary>История проверки</summary>
      <ol>{[...claim.history].reverse().map((entry) => <li key={entry.run_id}>
        <strong>{VERDICTS[entry.verdict].label}</strong> · {displayDate(entry.checked_at)}
        <p>{entry.explanation}</p>
        {entry.evidence.map((evidence) => <EvidenceLink key={`${evidence.document_id}-${evidence.line_from}-${evidence.line_to}`}
          projectId={projectId} evidence={evidence} onSource={onSource} />)}
      </li>)}</ol>
    </details>
  </article>;
}

export function Claims({ projectId, sources, onSource }: { projectId: string; sources: Source[]; onSource: SourceNavigation }) {
  const [verdict, setVerdict] = useState('all');
  const [sourceId, setSourceId] = useState('all');
  const [date, setDate] = useState('');
  const canCheck = sources.some((source) => TASK_SOURCE_KINDS.has(source.kind));
  const read = useCallback((signal: AbortSignal) => getClaimBoard(projectId, signal), [projectId]);
  const { view, busy, problem, run, reload } = useCheck(`${projectId}-${sources.length}`, read, () => startClaimBoard(projectId));
  const result = view?.result;
  const claims = result?.claims ?? [];
  const unchecked = result?.unchecked ?? [];
  const target = window.location.hash.slice(1);
  const visible = claims.filter((claim) => {
    const matchesVerdict = verdict === 'all' || claim.verdict === verdict;
    const matchesSourceAndDate = Object.entries(claim.mention_dates).some(([id, statedOn]) =>
      (sourceId === 'all' || sourceId === id) && (!date || date === statedOn));
    return matchesVerdict && matchesSourceAndDate;
  }).sort((left, right) => VERDICT_ORDER.indexOf(left.verdict) - VERDICT_ORDER.indexOf(right.verdict)
    || (right.stated_on ?? '').localeCompare(left.stated_on ?? ''));
  const mentionSources = new Set(claims.flatMap((claim) => Object.keys(claim.mention_dates)));
  useEffect(() => {
    if (result && target.startsWith('claim-')) document.getElementById(target)?.scrollIntoView({ block: 'center' });
  }, [result, target]);
  return <section className="meeting-review" aria-labelledby="claims-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ShieldCheck size={22} /></span><div>
      <h2 id="claims-heading">Утверждения</h2><p>Проверенные факты и история вердиктов по проекту.</p>
    </div></div>{canCheck && view && (view.status === 'idle' || view.status === 'failed' || view.outdated || unchecked.length > 0) &&
      <button className="button primary" onClick={run} disabled={busy}>{view.status === 'idle' ? 'Проверить источники' : 'Повторить проверку'}</button>}</div>
    <CheckStatus busy={busy} failed={view?.status === 'failed'} outdated={Boolean(view?.outdated)} partial={Boolean(result?.partial)} problem={problem} reload={reload} />
    {unchecked.length > 0 && <details className="claim-history panel">
      <summary>Строки, которые нужно допроверить ({unchecked.length})</summary>
      <ul>{unchecked.map((ref) => <li key={`${ref.document_id}:${ref.line_from}`}>
        <EvidenceLink projectId={projectId} evidence={ref} onSource={onSource} />
      </li>)}</ul>
    </details>}
    {!canCheck && <div className="panel decision-empty">Добавьте источник, чтобы проверить утверждения.</div>}
    {claims.length > 0 && <div className="board-filters" aria-label="Фильтры утверждений">
      <label>Вердикт<select value={verdict} onChange={(event) => setVerdict(event.target.value)}>
        <option value="all">Все вердикты</option>{VERDICT_ORDER.map((value) => <option key={value} value={value}>{VERDICTS[value].label}</option>)}
      </select></label>
      <label>Источник<select value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
        <option value="all">Все источники</option>{sources.filter((source) => mentionSources.has(source.id)).map((source) =>
          <option key={source.id} value={source.id}>{source.name}</option>)}
      </select></label>
      <label>Дата высказывания<input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
    </div>}
    {view?.status === 'complete' && !claims.length && !unchecked.length && <div className="panel decision-empty">В источниках проекта не найдено проверяемых утверждений.</div>}
    {claims.length > 0 && visible.length === 0 && <div className="panel decision-empty">По выбранным фильтрам утверждений нет.</div>}
    {visible.map((claim) => <ClaimCard key={claim.id} claim={claim} projectId={projectId} onSource={onSource} />)}
  </section>;
}
