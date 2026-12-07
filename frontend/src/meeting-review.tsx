import { Check, ClipboardCheck, ListRestart, LoaderCircle, Upload, X } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import type { FormEvent } from 'react';
import { getMinutes, getMinutesReviews, getRepeats, retryMinutesGeneration, startMinutesBatch, startRepeats, voteMinutes } from './api';
import type { Evidence, MinutesDecision, MinutesListItem, MinutesSummary, MinutesView, RepeatView, Source } from './api';
import { EvidenceLink } from './decisions';
import { MinutesDeliveryPanel } from './minutes-delivery';
import { MinutesTable } from './minutes-table';

type SourceNavigation = (id: string, fragment: string) => void;
const meetingDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const datesAndTimes = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' });
const STEP_STATUS = { queued: 'В очереди', running: 'В работе', complete: 'Готово', failed: 'Ошибка', waiting: 'Ждёт черновик', skipped: 'Черновик недоступен' };
const CHANGE_KIND = { decision: 'Решение', assignee: 'Исполнитель', deadline: 'Срок', condition: 'Условие', action: 'Поручение', other: 'Формулировка' };
const GENERATION_ERRORS: Record<string, string> = {
  invalid_output: 'Ответ модели не прошёл проверку протокола.',
  minutes_invalid_format: 'Ответ модели не соответствовал формату протокола.',
  minutes_invalid_citation: 'Модель указала неверные строки для цитаты.',
  minutes_invalid_text: 'Модель оставила пустую запись в протоколе.',
  rate_limit: 'Сервис модели временно ограничил запросы.',
  timeout: 'Модель не ответила вовремя.',
};

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Произошла ошибка. Попробуйте ещё раз.';
}

export function Citation({ projectId, evidence, onSource }: { projectId: string; evidence: Evidence; onSource: SourceNavigation }) {
  return <div className="review-citation"><blockquote>{evidence.quote}</blockquote><EvidenceLink projectId={projectId} evidence={evidence} onSource={onSource} /></div>;
}

export function Repeats({ projectId, sourceCount, onSource }: {
  projectId: string; sourceCount: number; onSource: SourceNavigation;
}) {
  const [view, setView] = useState<RepeatView | null>(null);
  const [problem, setProblem] = useState('');
  const [starting, setStarting] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const result = await getRepeats(projectId, controller.signal);
        if (controller.signal.aborted) return;
        setView(result);
        setProblem('');
        if (result.status === 'queued' || result.status === 'running') timer = setTimeout(read, 1400);
      } catch (error) { if (!controller.signal.aborted) setProblem(errorText(error)); }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, sourceCount, refresh]);

  async function run() {
    setStarting(true);
    setProblem('');
    try {
      setView(await startRepeats(projectId));
      setRefresh((stamp) => stamp + 1);
    } catch (error) { setProblem(errorText(error)); }
    finally { setStarting(false); }
  }

  const busy = starting || view?.status === 'queued' || view?.status === 'running';
  return <section className="meeting-review" aria-labelledby="repeats-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ListRestart size={22} /></span><div><h2 id="repeats-heading">Повторяющиеся вопросы</h2><p>Упоминания в разных встречах и зафиксированные ответы.</p></div></div>
      {sourceCount >= 2 && <button className="button primary" onClick={run} disabled={busy || (!view && !problem) || (view?.status === 'complete' && !view.outdated && !problem)}>{busy && <LoaderCircle className="spin" size={17} />}{view?.status === 'complete' ? 'Проверить источники снова' : 'Найти повторы'}</button>}
    </div>
    {problem && <div className="alert" role="alert">{problem} <button className="text-button" onClick={() => setRefresh((stamp) => stamp + 1)}>Обновить статус</button></div>}
    {busy && <div className="decision-notice" role="status">Сверяем вопросы в источниках…</div>}
    {view?.status === 'failed' && <div className="alert" role="alert">Поиск повторов завершился ошибкой. Его можно запустить снова.</div>}
    {!busy && sourceCount < 2 && <div className="panel decision-empty">Добавьте два протокола, расшифровки или заметки.</div>}
    {!busy && view?.outdated && <div className="decision-notice">В проекте появились новые источники. Запустите поиск ещё раз, чтобы учесть их.</div>}
    {view?.result?.partial && <div className="decision-notice">Длинные источники проверены частично.</div>}
    {view?.status === 'complete' && view.result?.topics.length === 0 && <div className="panel decision-empty">Повторяющихся вопросов в этих источниках не найдено.</div>}
    {view?.result?.topics.map((topic, index) => <article className="panel review-topic" key={`${topic.question}-${index}`}>
      <h3>{topic.question}</h3>
      {topic.answer ? <div className="review-answer"><span className="decision-status confirmed">Ответ зафиксирован</span><strong>{topic.answer.answer}</strong><EvidenceLink projectId={projectId} evidence={topic.answer.evidence} onSource={onSource} /></div> : <span className="decision-status proposed">Вопрос открыт</span>}
      <ul className="review-mentions" aria-label="Упоминания">{topic.mentions.map((mention) => <li key={`${mention.evidence.document_id}-${mention.evidence.line_from}`}>
        <p>{mention.date ? meetingDate.format(new Date(mention.date)) : 'Дата не указана'}</p><Citation projectId={projectId} evidence={mention.evidence} onSource={onSource} />
      </li>)}</ul>
    </article>)}
  </section>;
}

export function MinutesForm({ projectId, sources, preferredSource, onCreated, onUpload }: {
  projectId: string; sources: Source[]; preferredSource: string;
  onCreated: (reviews: MinutesSummary[]) => void; onUpload: () => void;
}) {
  const fieldId = useId();
  const transcripts = sources.filter(({ kind }) => kind === 'transcript');
  const otherSources = sources.filter(({ kind }) => kind === 'note' || kind === 'document');
  const [picked, setPicked] = useState(() => preferredSource ? [preferredSource] : transcripts.length === 1 ? [transcripts[0].id] : []);
  const [draftId, setDraftId] = useState('');
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState('');
  const selected = [...transcripts, ...otherSources].filter(({ id }) => picked.includes(id));
  const single = selected.length === 1 ? selected[0] : undefined;
  const drafts = sources.filter(({ kind, meeting_date }) => kind === 'minutes_draft' &&
    (!meeting_date || !single?.meeting_date || meeting_date === single.meeting_date));
  const selectedDraft = single ? drafts.find(({ id }) => id === draftId) : undefined;
  const allSelected = transcripts.length > 0 && transcripts.every(({ id }) => picked.includes(id));

  function choose(id: string, checked: boolean) {
    setPicked((current) => checked ? [...current, id] : current.filter((entry) => entry !== id));
    setDraftId('');
  }

  function selectAll() {
    setPicked((current) => {
      const byId = new Set(transcripts.map(({ id }) => id));
      const others = current.filter((id) => !byId.has(id));
      return allSelected ? others : [...byId, ...others];
    });
    setDraftId('');
  }

  function choices(items: Source[]) {
    return <div className="minutes-source-options">{items.map((source) => <label key={source.id}>
      <input type="checkbox" checked={picked.includes(source.id)} onChange={(event) => choose(source.id, event.target.checked)} />
      <span>{source.name}{source.meeting_date && <small>{meetingDate.format(new Date(source.meeting_date))}</small>}</span>
    </label>)}</div>;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!selected.length || sending) return;
    setSending(true);
    setProblem('');
    try {
      onCreated(await startMinutesBatch(projectId, selected.map((source) => ({
        transcript_id: source.id, draft_document_id: selectedDraft?.id ?? null,
        use_source_as_transcript: source.kind !== 'transcript',
      }))));
    } catch (error) { setProblem(errorText(error)); }
    finally { setSending(false); }
  }

  return <form className="minutes-form" onSubmit={submit}>
    <fieldset className="minutes-form-fields" disabled={sending}>
      <legend>Расшифровки проекта</legend>
      {transcripts.length > 0 ? <>
        {transcripts.length > 1 && <button type="button" className="text-button" onClick={selectAll}>{allSelected ? 'Снять выбор со всех' : 'Выбрать все расшифровки'}</button>}
        {choices(transcripts)}
      </> : <p className="minutes-form-note">В проекте пока нет источников с типом «Расшифровка».</p>}
      {otherSources.length > 0 && <details className="minutes-other-sources">
        <summary>Использовать заметку или документ как расшифровку</summary>
        {choices(otherSources)}
      </details>}
      {single && <div className="review-field"><label htmlFor={`${fieldId}-draft`}>Черновик</label>
        <select id={`${fieldId}-draft`} value={selectedDraft?.id ?? ''} onChange={(event) => setDraftId(event.target.value)}>
          <option value="">Сгенерировать черновик</option>
          {drafts.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
        </select>
      </div>}
      {selected.length > 1 && <p className="minutes-form-note">Для каждой выбранной расшифровки будет свой черновик и отдельная сверка.</p>}
    </fieldset>
    {problem && <div className="alert" role="alert">{problem}</div>}
    <div className="minutes-form-actions">
      <button type="button" className="text-button" disabled={sending} onClick={onUpload}><Upload size={16} />Загрузить расшифровку</button>
      <button className="button primary" disabled={!selected.length || sending}>
        {sending && <LoaderCircle className="spin" size={17} />}
        {selectedDraft ? 'Сверить черновик' : selected.length > 1 ? `Создать протоколы (${selected.length})` : 'Создать протокол'}
      </button>
    </div>
  </form>;
}

export function Minutes({ projectId, sources, reviewId, creationVersion, openReview, onSource }: {
  projectId: string; sources: Source[]; reviewId?: string; creationVersion: number;
  openReview: (id?: string) => void; onSource: SourceNavigation;
}) {
  const [summaries, setSummaries] = useState<MinutesListItem[] | null>(null);
  const [view, setView] = useState<MinutesView | null>(null);
  const [voting, setVoting] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [problem, setProblem] = useState('');
  const [refresh, setRefresh] = useState(0);
  const active = view?.id === reviewId ? view : null;

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const rows = await getMinutesReviews(projectId, controller.signal);
        if (controller.signal.aborted) return;
        setSummaries(rows);
        if (rows.some((item) => item.status === 'processing')) timer = setTimeout(read, 2000);
      } catch (error) { if (!controller.signal.aborted) setProblem(errorText(error)); }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, creationVersion, refresh]);

  useEffect(() => {
    if (!reviewId) return;
    const id = reviewId;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const result = await getMinutes(projectId, id, controller.signal);
        if (controller.signal.aborted) return;
        setView(result);
        if (['queued', 'running', 'waiting'].includes(result.check.status)) timer = setTimeout(read, 1400);
      } catch (error) { if (!controller.signal.aborted) setProblem(errorText(error)); }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, reviewId, creationVersion, refresh]);

  async function vote(index: number, decision: MinutesDecision) {
    if (!active || voting) return;
    setVoting(true);
    setProblem('');
    try {
      const saved = await voteMinutes(projectId, active.id, index, decision, active.version);
      setView(saved);
      if (saved.changes.length === saved.actions.length) setRefresh((stamp) => stamp + 1);
    }
    catch (error) {
      setProblem(errorText(error));
      setRefresh((stamp) => stamp + 1);
    } finally { setVoting(false); }
  }

  async function retryGeneration() {
    if (!active || retrying) return;
    setRetrying(true);
    setProblem('');
    try {
      setView(await retryMinutesGeneration(projectId, active.id));
      setRefresh((stamp) => stamp + 1);
    } catch (error) { setProblem(errorText(error)); }
    finally { setRetrying(false); }
  }

  return <section className="meeting-review" aria-labelledby="minutes-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ClipboardCheck size={22} /></span><div><h2 id="minutes-heading">Протокол встречи</h2><p>Создайте черновик и сверьте его с расшифровкой.</p></div></div></div>
    {!!summaries?.length && <MinutesTable projectId={projectId} rows={summaries} sources={sources} reviewId={reviewId}
      openReview={(id) => { setProblem(''); openReview(id); }} />}
    {problem && <div className="alert" role="alert">{problem}</div>}
    {(!summaries || (reviewId && !active)) && !problem && <div className="decision-notice" role="status"><LoaderCircle className="spin" size={18} />Загружаем протоколы…</div>}
    {!reviewId && summaries?.length === 0 && <div className="panel decision-empty">Нажмите «Новый протокол», чтобы выбрать расшифровки проекта.</div>}
    {active && <>
      <div className="review-steps" aria-label="Этапы разбора" aria-live="polite">
        <span>{active.generation ? `Генерация · ${STEP_STATUS[active.generation.status]}` : 'Загруженный черновик'}</span>
        <span>Независимая сверка · {STEP_STATUS[active.check.status]}</span>
      </div>
      {active.check.status === 'failed' && <div className="alert" role="alert">Сверка завершилась ошибкой. Откройте «Новый протокол» и выберите те же материалы.</div>}
      {active.generation?.status === 'failed' && <div className="alert" role="alert">
        <span>{GENERATION_ERRORS[active.generation.failure ?? ''] ?? 'Не удалось создать черновик протокола.'}</span>
        <button type="button" className="text-button" disabled={retrying} onClick={() => void retryGeneration()}>Повторить генерацию</button>
      </div>}
      {active.generation?.failure?.startsWith('minutes_invalid_') && ['queued', 'running'].includes(active.generation.status) &&
        <div className="decision-notice" role="status">Повторяем генерацию по фрагментам расшифровки.</div>}
      {active.check.status === 'complete' && active.draft?.some((line) => line.trim()) && <MinutesDeliveryPanel
        key={active.id} projectId={projectId} review={active} voting={voting} onApproval={(saved) => {
          setView(saved);
          setRefresh((stamp) => stamp + 1);
        }}
      />}
      <div className="review-layout">
        <article className="panel review-draft"><h3>{active.finalized_at ? 'Согласованный протокол' : 'Черновик'} {active.version > 0 && <small>Версия {active.version}</small>}</h3>
          {active.draft ? active.draft.some((line) => line.trim()) ? <ol>{active.draft.map((line, index) => line.trim() && <li key={index} value={index + 1}>{line}
            {active.version === 1 && active.generated?.lines[index]?.evidence && <EvidenceLink projectId={projectId} evidence={active.generated.lines[index].evidence} onSource={onSource} />}
          </li>)}</ol> : <p>В расшифровке нет записей для протокола.</p> : active.generation?.status !== 'failed' && <p>Черновик появится после генерации.</p>}
        </article>
        <section className="review-changes" aria-label="Правки протокола"><h3>Предложенные правки</h3>
          {active.check.status === 'complete' && active.changes.length === 0 && <div className="panel decision-empty">Существенных расхождений не найдено.</div>}
          {active.changes.map((change, index) => {
            const action = active.actions.find((item) => item.change_index === index);
            return <article className="panel review-change" key={index}>
              <div className="review-change-head"><span className="decision-status proposed">{CHANGE_KIND[change.kind]}</span>{action && <span className={action.decision === 'accepted' ? 'decision-status confirmed' : 'decision-status disputed'}>{action.decision === 'accepted' ? 'Принята' : 'Отклонена'}</span>}</div>
              <h4>{change.reason}</h4>
              <dl className="review-comparison"><div><dt>В черновике</dt><dd>{change.original ?? 'Строка отсутствует'}</dd></div><div><dt>Предложение</dt><dd>{change.replacement}</dd></div></dl>
              <Citation projectId={projectId} evidence={change.evidence} onSource={onSource} />
              {!action && <div className="review-change-actions"><button className="button primary" disabled={voting} onClick={() => vote(index, 'accepted')}><Check size={16} />Принять</button><button className="button secondary" disabled={voting} onClick={() => vote(index, 'rejected')}><X size={16} />Отклонить</button></div>}
              {action && <small>{datesAndTimes.format(new Date(action.created_at))} · версия {action.version}</small>}
            </article>;
          })}
        </section>
      </div>
      <details className="review-run-log"><summary>Записи обработки</summary><ul>
        {active.generation && <li>Генерация · {STEP_STATUS[active.generation.status]} · <code>{active.generation.id}</code></li>}
        <li>Сверка · {STEP_STATUS[active.check.status]} · <code>{active.check.id}</code></li>
      </ul></details>
    </>}
  </section>;
}
