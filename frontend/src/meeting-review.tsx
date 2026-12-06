import { Check, ClipboardCheck, ListRestart, LoaderCircle, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { getMinutes, getMinutesReviews, getRepeats, startMinutes, startRepeats, voteMinutes } from './api';
import type { Evidence, MinutesDecision, MinutesSummary, MinutesView, RepeatView, Source } from './api';
import { EvidenceLink } from './decisions';
import { MinutesDeliveryPanel } from './minutes-delivery';

type SourceNavigation = (id: string, fragment: string) => void;
const meetingDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const datesAndTimes = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' });
const STEP_STATUS = { queued: 'В очереди', running: 'В работе', complete: 'Готово', failed: 'Ошибка', waiting: 'Ждёт черновик', skipped: 'Черновик недоступен' };
const CHANGE_KIND = { decision: 'Решение', assignee: 'Исполнитель', deadline: 'Срок', condition: 'Условие', action: 'Поручение', other: 'Формулировка' };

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

export function Minutes({ projectId, sources, reviewId, openReview, onSource }: {
  projectId: string; sources: Source[]; reviewId?: string; openReview: (id?: string) => void; onSource: SourceNavigation;
}) {
  const [summaries, setSummaries] = useState<MinutesSummary[]>([]);
  const [view, setView] = useState<MinutesView | null>(null);
  const [transcriptId, setTranscriptId] = useState('');
  const [draftId, setDraftId] = useState('');
  const [sending, setSending] = useState(false);
  const [voting, setVoting] = useState(false);
  const [problem, setProblem] = useState('');
  const [refresh, setRefresh] = useState(0);
  const transcripts = sources.filter((source) => source.kind === 'transcript');
  const selectedTranscript = transcripts.find((source) => source.id === transcriptId) ?? transcripts[0];
  const drafts = sources.filter((source) => source.kind === 'minutes_draft' &&
    (!source.meeting_date || !selectedTranscript?.meeting_date || source.meeting_date === selectedTranscript.meeting_date));
  const selectedDraft = drafts.find((source) => source.id === draftId);
  const active = view?.id === reviewId ? view : null;

  useEffect(() => {
    const controller = new AbortController();
    getMinutesReviews(projectId, controller.signal).then(setSummaries).catch((error) => {
      if (!controller.signal.aborted) setProblem(errorText(error));
    });
    return () => controller.abort();
  }, [projectId, refresh]);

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
  }, [projectId, reviewId, refresh]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!selectedTranscript || sending) return;
    setSending(true);
    setProblem('');
    try {
      const created = await startMinutes(projectId, selectedTranscript.id, selectedDraft?.id);
      setView(created);
      openReview(created.id);
      setRefresh((stamp) => stamp + 1);
    } catch (error) { setProblem(errorText(error)); }
    finally { setSending(false); }
  }

  async function vote(index: number, decision: MinutesDecision) {
    if (!active || voting) return;
    setVoting(true);
    setProblem('');
    try { setView(await voteMinutes(projectId, active.id, index, decision, active.version)); }
    catch (error) {
      setProblem(errorText(error));
      setRefresh((stamp) => stamp + 1);
    } finally { setVoting(false); }
  }

  function sourceName(id: string) {
    return sources.find((source) => source.id === id)?.name ?? 'Загруженный источник';
  }

  return <section className="meeting-review" aria-labelledby="minutes-heading">
    <div className="review-heading"><div className="section-intro"><span className="tile-icon"><ClipboardCheck size={22} /></span><div><h2 id="minutes-heading">Протокол встречи</h2><p>Создайте черновик и сверьте его с расшифровкой.</p></div></div></div>
    {summaries.length > 0 && <div className="review-picker">
      <label htmlFor="minutes-review">Разборы протоколов</label>
      <select id="minutes-review" value={reviewId ?? ''} onChange={(event) => { setProblem(''); openReview(event.target.value || undefined); }}>
        <option value="">Новый разбор</option>
        {summaries.map((item) => <option key={item.id} value={item.id}>{sourceName(item.transcript_id)} · {item.draft_document_id ? sourceName(item.draft_document_id) : 'сгенерированный черновик'} · {datesAndTimes.format(new Date(item.created_at))}</option>)}
      </select>
    </div>}
    {problem && <div className="alert" role="alert">{problem}</div>}
    {!active && reviewId && !problem && <div className="decision-notice" role="status"><LoaderCircle className="spin" size={18} />Загружаем разбор…</div>}
    {(!reviewId || active?.check.status === 'failed' || active?.check.status === 'skipped') && (selectedTranscript ?
      <form className="panel review-form" onSubmit={submit}>
        <div className="review-field"><label htmlFor="minutes-transcript">Расшифровка</label>
          <select id="minutes-transcript" value={selectedTranscript.id} onChange={(event) => { setTranscriptId(event.target.value); setDraftId(''); }}>
          {transcripts.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
        </select></div>
        <div className="review-field"><label htmlFor="minutes-draft">Черновик</label>
          <select id="minutes-draft" value={selectedDraft?.id ?? ''} onChange={(event) => setDraftId(event.target.value)}>
          <option value="">Сгенерировать черновик</option>
          {drafts.map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
        </select></div>
        <button className="button primary" disabled={sending}>{sending && <LoaderCircle className="spin" size={17} />}{selectedDraft ? 'Сверить черновик' : 'Создать и сверить'}</button>
      </form> : <div className="panel decision-empty">Добавьте источник типа «Расшифровка» для разбора встречи.</div>)}
    {active && <>
      <div className="review-steps" aria-label="Этапы разбора" aria-live="polite">
        <span>{active.generation ? `Генерация · ${STEP_STATUS[active.generation.status]}` : 'Загруженный черновик'}</span>
        <span>Независимая сверка · {STEP_STATUS[active.check.status]}</span>
      </div>
      {active.check.status === 'failed' && <div className="alert" role="alert">Сверка завершилась ошибкой. Можно запустить разбор снова.</div>}
      {active.check.status === 'skipped' && <div className="alert" role="alert">Генерация завершилась ошибкой. Можно запустить разбор снова.</div>}
      {active.check.status === 'complete' && active.draft?.some((line) => line.trim()) && <MinutesDeliveryPanel
        key={active.id} projectId={projectId} review={active} voting={voting} onApproval={setView}
      />}
      <div className="review-layout">
        <article className="panel review-draft"><h3>{active.finalized_at ? 'Согласованный протокол' : 'Черновик'} {active.version > 0 && <small>Версия {active.version}</small>}</h3>
          {active.draft ? active.draft.some((line) => line.trim()) ? <ol>{active.draft.map((line, index) => line.trim() && <li key={index} value={index + 1}>{line}
            {active.version === 1 && active.generated?.lines[index]?.evidence && <EvidenceLink projectId={projectId} evidence={active.generated.lines[index].evidence} onSource={onSource} />}
          </li>)}</ol> : <p>В расшифровке нет записей для протокола.</p> : <p>Черновик появится после генерации.</p>}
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
