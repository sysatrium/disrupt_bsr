import { ArrowUpRight, CircleHelp } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { confirmQuestion, getQuestions, setQuestionTask, startQuestions } from './api';
import type { ProjectQuestion, QuestionsView, Source, TaskAction } from './api';
import { EvidenceLink } from './decisions';
import { CheckStatus, TASK_SOURCE_KINDS, TASK_STATES, displayDate, useCheck } from './project-checks';
import { BoardSortField, CreationDate, compareBoardDates } from './board-dates';
import type { BoardSort } from './board-dates';

type OpenSource = (id: string, fragment: string) => void;
const STATES: Record<ProjectQuestion['state'], string> = { open: 'Открыт', waiting: 'Ждёт ответа', closed: 'Закрыт' };

function QuestionCard({ projectId, question, tasks, onSource, onChange }: {
  projectId: string; question: ProjectQuestion; tasks: TaskAction[]; onSource: OpenSource; onChange: (view: QuestionsView) => void;
}) {
  const [selectedTask, setSelectedTask] = useState('');
  const [answer, setAnswer] = useState('');
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  const [notice, setNotice] = useState('');
  const task = tasks.find((item) => item.id === question.task_id);
  const viewAnswer = question.confirmed_answer ?? question.suggested_answer;

  async function save(change: () => Promise<QuestionsView>, completed = '') {
    setSaving(true);
    setProblem('');
    setNotice('');
    try { onChange(await change()); setNotice(completed); }
    catch (error) { setProblem(error instanceof Error ? error.message : 'Изменение не сохранено.'); }
    finally { setSaving(false); }
  }

  return <article className="panel project-check-card" id={`question-${question.id}`}>
    <div className="project-check-tags"><span className={`decision-status ${question.state === 'closed' ? 'confirmed' : 'proposed'}`}>
      {STATES[question.state]}
    </span>{question.requires_review && <span className="decision-status disputed">Требует проверки</span>}<CreationDate item={question} /></div>
    <h3>{question.question}</h3>
    {question.mentions.length > 0 && <div className="task-mentions"><p className="check-evidence-label">Упоминания</p><ul>{question.mentions.map((mention) =>
      <li key={`${mention.document_id}-${mention.line_from}-${mention.line_to}`}>
        <EvidenceLink projectId={projectId} evidence={mention} onSource={onSource} />
      </li>)}</ul></div>}
    {task && <div className="check-record">
      <p className="check-evidence-label">Связанное поручение</p>
      <a className="text-button" href={`/projects/${projectId}/tasks#task-${task.id}`}>{task.action}<ArrowUpRight size={14} /></a>
      <p className="check-summary">{[TASK_STATES[task.state], task.member_name ?? task.assignee,
        task.due_on ? displayDate(task.due_on) : task.due_quote].filter(Boolean).join(' · ')}</p>
    </div>}
    {notice && <p className="check-summary" role="status">{notice}</p>}
    {!question.task_id && question.state !== 'closed' && <div className="question-actions">
      <button className="button primary" disabled={saving} onClick={() => void save(() => setQuestionTask(projectId, question.id, {}), 'Поручение создано')}>Создать поручение</button>
      {tasks.length > 0 && <form className="board-filters" onSubmit={(event) => {
        event.preventDefault();
        if (selectedTask) void save(() => setQuestionTask(projectId, question.id, { task_id: selectedTask }));
      }}>
        <label>Существующее поручение<select value={selectedTask} onChange={(event) => setSelectedTask(event.target.value)}>
          <option value="">Выберите поручение</option>
          {tasks.map((option) => <option key={option.id} value={option.id}>{option.action}</option>)}
        </select></label>
        <button className="button secondary" disabled={!selectedTask || saving}>Привязать</button>
      </form>}
    </div>}
    {viewAnswer && <div className="check-record">
      <p className="check-evidence-label">{question.confirmed_answer ? 'Подтверждённый ответ' : 'Предложенный ответ'}</p>
      <p>{viewAnswer.text}</p>
      {viewAnswer.evidence && <EvidenceLink projectId={projectId} evidence={viewAnswer.evidence} onSource={onSource} />}
      {question.suggested_answer && question.state !== 'closed' && <button className="button secondary" disabled={saving}
        onClick={() => void save(() => confirmQuestion(projectId, question.id, { suggestion: viewAnswer }))}>Подтвердить ответ из источника</button>}
    </div>}
    {question.state !== 'closed' && <form className="question-answer" onSubmit={(event) => {
      event.preventDefault();
      if (answer.trim()) void save(() => confirmQuestion(projectId, question.id, { text: answer.trim() }));
    }}>
      <label htmlFor={`answer-${question.id}`}>Ответ вручную</label>
      <textarea id={`answer-${question.id}`} rows={2} maxLength={1600} value={answer} onChange={(event) => setAnswer(event.target.value)} />
      <button className="button secondary" disabled={saving || !answer.trim()}>Подтвердить ответ и закрыть</button>
    </form>}
    {problem && <p className="alert" role="alert">{problem}</p>}
  </article>;
}

export function Questions({ projectId, sources, onSource }: { projectId: string; sources: Source[]; onSource: OpenSource }) {
  const read = useCallback((signal: AbortSignal) => getQuestions(projectId, signal), [projectId]);
  const { view, busy, problem, run, reload, applyView } = useCheck(`${projectId}-${sources.length}`, read, () => startQuestions(projectId));
  const [state, setState] = useState(() => new URLSearchParams(location.search).has('source') ? 'all' : 'active');
  const [sourceId, setSourceId] = useState(() => new URLSearchParams(location.search).get('source') ?? 'all');
  const [sort, setSort] = useState<BoardSort>('newest');
  const canCollect = sources.some((source) => TASK_SOURCE_KINDS.has(source.kind));
  const questions = view?.result?.questions ?? [];
  const tasks = view?.tasks?.actions ?? [];
  const target = location.hash.slice(1);
  const listed = questions.filter((question) => target === `question-${question.id}` || (
    (state === 'all' || (state === 'active' ? question.state !== 'closed' : state === question.state))
    && (sourceId === 'all' || question.mentions.some((mention) => mention.document_id === sourceId))))
    .sort((left, right) => compareBoardDates(left, right, sort) || left.id.localeCompare(right.id));
  const questionSources = new Set(questions.flatMap((question) => question.mentions.map((mention) => mention.document_id)));
  useEffect(() => {
    if (view?.result && target.startsWith('question-')) document.getElementById(target)?.scrollIntoView({ block: 'center' });
  }, [view?.result, target]);

  return <section className="meeting-review" aria-labelledby="questions-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><CircleHelp size={22} /></span><div>
      <h2 id="questions-heading">Открытые вопросы</h2><p>Что нужно выяснить, кто занимается вопросом и какой ответ подтверждён.</p>
    </div></div>{canCollect && (view?.status === 'idle' || view?.status === 'failed') &&
      <button className="button primary" onClick={run} disabled={busy}>{view.status === 'failed' ? 'Повторить сбор' : 'Собрать вопросы'}</button>}</div>
    <CheckStatus busy={busy} failed={view?.status === 'failed'} outdated={Boolean(view?.outdated)} partial={Boolean(view?.result?.partial)} problem={problem} reload={reload} />
    {!canCollect && <div className="panel decision-empty">Добавьте источник, чтобы собрать вопросы.</div>}
    {view?.status === 'complete' && !questions.length && <div className="panel decision-empty">В источниках проекта пока нет открытых вопросов.</div>}
    {questions.length > 0 && <div className="board-filters" aria-label="Фильтры открытых вопросов">
      <BoardSortField sort={sort} onChange={setSort} />
      <label>Статус<select value={state} onChange={(event) => setState(event.target.value)}>
        <option value="active">Незакрытые</option><option value="all">Все статусы</option>
        {Object.entries(STATES).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
      <label>Источник<select value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
        <option value="all">Все источники</option>
        {sources.filter((source) => questionSources.has(source.id) || source.id === sourceId).map((source) =>
          <option key={source.id} value={source.id}>{source.name}</option>)}
      </select></label>
    </div>}
    {questions.length > 0 && !listed.length && <div className="panel decision-empty">По выбранным фильтрам вопросов нет.</div>}
    {listed.map((question) => <QuestionCard key={question.id} projectId={projectId} question={question} tasks={tasks} onSource={onSource} onChange={applyView} />)}
  </section>;
}
