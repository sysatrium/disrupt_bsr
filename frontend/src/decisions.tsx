import { AlertTriangle, ArrowUpRight, CheckCircle2, History, LoaderCircle } from 'lucide-react';
import { useEffect, useState } from 'react';
import { getDecisionHistory, retryDecisionHistory } from './api';
import type { DecisionEvent, DecisionHistoryView, Evidence } from './api';

const LABELS: Record<DecisionEvent['status'], string> = {
  confirmed: 'Согласовано', proposed: 'Предложение', disputed: 'Расхождение',
};
const dateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
const uploadFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });

export function EvidenceLink({ projectId, evidence: source, onSource }: {
  projectId: string; evidence: Evidence; onSource: (id: string, fragment: string) => void;
}) {
  const fragment = `#L${source.line_from}-L${source.line_to}`;
  return <a className="text-button decision-source" href={`/projects/${projectId}/sources/${source.document_id}${fragment}`} onClick={(click) => {
    if (click.metaKey || click.ctrlKey || click.shiftKey || click.altKey) return;
    click.preventDefault();
    onSource(source.document_id, fragment);
  }}>
    {source.document_name} · {source.line_from === source.line_to ? `строка ${source.line_from}` : `строки ${source.line_from}–${source.line_to}`}
    <ArrowUpRight size={14} />
  </a>;
}

function DecisionCard({ projectId, event, current = false, onSource }: {
  projectId: string; event: DecisionEvent; current?: boolean; onSource: (id: string, fragment: string) => void;
}) {
  return <article className={`decision-card ${event.status} ${current ? 'active-decision' : ''}`}>
    <div className="decision-card-meta">
      <span className={`decision-status ${event.status}`}>
        {current && <CheckCircle2 size={13} />}
        {current ? 'Действующее решение' : LABELS[event.status]}
      </span>
      {event.date ? <time className="card-date" dateTime={event.date}>Дата события · {dateFormat.format(new Date(event.date))}</time>
        : event.source_uploaded_at ? <time className="card-date" dateTime={event.source_uploaded_at}>
          Загружен источник · {uploadFormat.format(new Date(event.source_uploaded_at))}</time>
        : <span className="card-date">Дата события неизвестна</span>}
    </div>
    <p className="decision-statement">{event.statement}</p>
    {event.people.length > 0 && <p className="decision-people">{event.people.join(', ')}</p>}
    <blockquote>{event.evidence.quote}</blockquote>
    <EvidenceLink projectId={projectId} evidence={event.evidence} onSource={onSource} />
  </article>;
}

export function Decisions({ projectId, onSource }: {
  projectId: string; onSource: (id: string, fragment: string) => void;
}) {
  const [view, setView] = useState<DecisionHistoryView | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const result = await getDecisionHistory(projectId, controller.signal);
        if (controller.signal.aborted) return;
        setView(result);
        setError('');
        timer = setTimeout(read, result.status === 'queued' || result.status === 'running' ? 1400 : 8000);
      } catch (problem) {
        if (!controller.signal.aborted) {
          setError(problem instanceof Error ? problem.message : 'История пока недоступна.');
          timer = setTimeout(read, 8000);
        }
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, retry]);

  const busy = view?.status === 'queued' || view?.status === 'running';
  return <section className="decision-workspace" aria-labelledby="decision-heading">
    <div className="decision-heading"><span className="tile-icon"><History size={22} /></span><div><h2 id="decision-heading">История решений</h2><p>Договорённости, предложения и расхождения с опорой на исходные документы.</p></div></div>
    {error && <div className="alert" role="alert"><AlertTriangle size={17} /><div>{error} <button className="text-button" onClick={() => { setError(''); setRetry((stamp) => stamp + 1); }}>Повторить</button></div></div>}
    {(!view || busy) && !error && <div className="decision-notice" role="status"><LoaderCircle className="spin" size={18} />{busy ? 'Сверяем решения по источникам…' : 'Загружаем историю…'}{view?.from_previous_snapshot && ' Пока показана предыдущая версия.'}</div>}
    {view?.status === 'failed' && <div className="alert" role="alert"><AlertTriangle size={17} /><div>Не удалось обновить историю. {view.from_previous_snapshot ? 'Показана последняя готовая версия.' : 'Исходные документы доступны во вкладке «Источники».'}
      <button className="text-button" onClick={async () => {
        try { setView(await retryDecisionHistory(projectId)); setRetry((stamp) => stamp + 1); }
        catch (problem) { setError(problem instanceof Error ? problem.message : 'История пока недоступна.'); }
      }}>Повторить анализ</button></div></div>}
    {view?.status === 'idle' && <div className="panel decision-empty">Добавьте протокол или расшифровку, чтобы собрать историю.</div>}
    {view?.history?.partial && <div className="decision-notice">История собрана частично. Для проверки используйте полные тексты источников.</div>}
    {view?.status === 'complete' && view.history?.topics.length === 0 && <div className="panel decision-empty">В источниках пока нет решений с проверяемой цитатой.</div>}
    {view?.history?.topics.map((topic, index) => {
      const timeline = [...topic.events].sort((first, second) => {
        const firstDate = first.date ?? first.source_uploaded_at?.slice(0, 10);
        const secondDate = second.date ?? second.source_uploaded_at?.slice(0, 10);
        if (!firstDate || !secondDate) return Number(Boolean(secondDate)) - Number(Boolean(firstDate));
        return firstDate.localeCompare(secondDate);
      });
      const discrepancy = [...timeline].reverse().find((event) => event.status === 'disputed');
      return <section className="decision-topic panel" key={`${topic.title}-${index}`}>
        <h3>{topic.title}</h3>
        <div className="decision-summary">
          {topic.current ? <DecisionCard event={topic.current} current projectId={projectId} onSource={onSource} /> : <p className="decision-notice">Подтверждённое решение ещё не зафиксировано.</p>}
          {discrepancy && <DecisionCard event={discrepancy} projectId={projectId} onSource={onSource} />}
        </div>
        <h4>Хронология</h4>
        <ol className="decision-timeline">
          {timeline.map((event, eventIndex) => <li key={`${event.evidence.document_id}-${eventIndex}`}><DecisionCard event={event} projectId={projectId} onSource={onSource} /></li>)}
        </ol>
      </section>;
    })}
  </section>;
}
