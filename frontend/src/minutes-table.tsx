import { ArrowDown, ArrowUp, Clipboard } from 'lucide-react';
import { useState } from 'react';
import { getMinutesDelivery } from './api';
import type { MinutesListItem, Source } from './api';
import type { BoardSort } from './board-dates';
import { copyPublishedMinutes } from './minutes-delivery';

const meetingFormat = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeZone: 'UTC' });
const STATUS: Record<MinutesListItem['status'], { label: string; tone: string }> = {
  processing: { label: 'В обработке', tone: 'neutral' },
  review: { label: 'На согласовании', tone: 'proposed' },
  ready: { label: 'Готов к согласованию', tone: 'proposed' },
  approved: { label: 'Согласован', tone: 'confirmed' },
  empty: { label: 'Нет записей', tone: 'neutral' },
  failed: { label: 'Ошибка', tone: 'disputed' },
};

function compareMeetingDates(left: MinutesListItem, right: MinutesListItem, sort: BoardSort) {
  const byMeeting = left.meeting_date && right.meeting_date
    ? (sort === 'newest' ? right.meeting_date.localeCompare(left.meeting_date) : left.meeting_date.localeCompare(right.meeting_date))
    : Number(Boolean(right.meeting_date)) - Number(Boolean(left.meeting_date));
  return byMeeting || Date.parse(right.created_at) - Date.parse(left.created_at) || left.id.localeCompare(right.id);
}

export function MinutesTable({ projectId, rows, sources, reviewId, openReview }: {
  projectId: string; rows: MinutesListItem[]; sources: Source[]; reviewId?: string; openReview: (id: string) => void;
}) {
  const [sort, setSort] = useState<BoardSort>('newest');
  const [copying, setCopying] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ text: string; error: boolean } | null>(null);
  const names = new Map(sources.map((source) => [source.id, source.name]));
  const sorted = [...rows].sort((left, right) => compareMeetingDates(left, right, sort));
  const SortIcon = sort === 'newest' ? ArrowDown : ArrowUp;

  async function copy(review: MinutesListItem) {
    setCopying(review.id);
    setFeedback(null);
    try {
      await copyPublishedMinutes(async () => (await getMinutesDelivery(projectId, review.id)).minutes);
      setFeedback({ text: 'Протокол скопирован.', error: false });
    } catch {
      setFeedback({ text: 'Не удалось скопировать протокол. Откройте его, чтобы скачать TXT.', error: true });
    } finally { setCopying(null); }
  }

  return <section className="minutes-registry" aria-label="Разборы протоколов">
    <div className="panel minutes-table-scroll">
      <table className="minutes-table">
        <caption className="sr-only">Разборы протоколов</caption>
        <thead><tr>
          <th scope="col">Протокол</th>
          <th scope="col" aria-sort={sort === 'newest' ? 'descending' : 'ascending'}>
            <button type="button" className="minutes-sort" onClick={() => setSort(sort === 'newest' ? 'oldest' : 'newest')}
              aria-label={`Дата встречи. ${sort === 'newest' ? 'Сначала новые' : 'Сначала старые'}`}>
              <span className="minutes-date-full">Дата встречи</span><span className="minutes-date-short" aria-hidden="true">Дата</span>
              <SortIcon size={15} aria-hidden="true" />
            </button>
          </th>
          <th scope="col">Статус</th>
          <th scope="col"><span className="sr-only">Действия</span></th>
        </tr></thead>
        <tbody>{sorted.map((item) => {
          const name = names.get(item.transcript_id) ?? 'Расшифровка';
          const status = STATUS[item.status];
          return <tr key={item.id} className={item.id === reviewId ? 'selected' : undefined}>
            <th scope="row">
              <button type="button" className="text-button minutes-open" aria-current={item.id === reviewId ? 'true' : undefined}
                aria-label={`Открыть протокол ${name}`} onClick={() => openReview(item.id)}>{name}</button>
              {item.draft_document_id && <small>{names.get(item.draft_document_id) ?? 'Загруженный черновик'}</small>}
            </th>
            <td>{item.meeting_date ? <time dateTime={item.meeting_date}>{meetingFormat.format(new Date(item.meeting_date))}</time> : <span className="minutes-date-unknown">Не указана</span>}</td>
            <td><span className={`decision-status ${status.tone}`}>{status.label}</span></td>
            <td>{item.status === 'approved' && <button type="button" className="text-button minutes-copy" disabled={copying !== null}
              aria-label={`Скопировать протокол ${name}`} onClick={() => void copy(item)}>
              <Clipboard size={15} aria-hidden="true" /><span>{copying === item.id ? 'Копируем…' : 'Копировать'}</span>
            </button>}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    {feedback && <p className={feedback.error ? 'alert' : 'decision-notice'} role={feedback.error ? 'alert' : 'status'}>{feedback.text}</p>}
  </section>;
}
