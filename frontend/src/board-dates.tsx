export type BoardSort = 'newest' | 'oldest';

type BoardDates = { created_at: string | null; source_uploaded_at: string | null };

const boardDate = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });

export function compareBoardDates(left: BoardDates, right: BoardDates, order: BoardSort) {
  const first = left.created_at ?? left.source_uploaded_at;
  const second = right.created_at ?? right.source_uploaded_at;
  if (!first || !second) return Number(Boolean(second)) - Number(Boolean(first));
  const difference = new Date(first).getTime() - new Date(second).getTime();
  return order === 'oldest' ? difference : -difference;
}

export function BoardSortField({ sort, onChange }: { sort: BoardSort; onChange: (value: BoardSort) => void }) {
  return <label>Сортировка<select value={sort} onChange={(event) => onChange(event.target.value as BoardSort)}>
    <option value="newest">Сначала новые</option><option value="oldest">Сначала старые</option>
  </select></label>;
}

export function CreationDate({ item }: { item: BoardDates }) {
  const date = item.created_at ?? item.source_uploaded_at;
  if (!date) return <span className="card-date">Дата создания неизвестна</span>;
  return <time className="card-date" dateTime={date}>
    {item.created_at ? 'Дата создания' : 'Загружен источник'} · {boardDate.format(new Date(date))}
  </time>;
}
