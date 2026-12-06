import { ClipboardList, Link, LoaderCircle, Plus, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { acceptInvitation, addMember, getMyTasks, getTeam, renewInvitation } from './api';
import type { AssignedTask, Invitation, Member } from './api';
import { displayDate, TASK_STATES } from './project-checks';
import { BoardSortField, CreationDate, compareBoardDates } from './board-dates';
import type { BoardSort } from './board-dates';

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Действие недоступно. Попробуйте ещё раз.';
}

export function Team({ projectId }: { projectId: string }) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invite, setInvite] = useState<Invitation | null>(null);
  const [problem, setProblem] = useState('');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const inviteUrl = invite ? `${window.location.origin}/invite#${invite.token}` : '';

  useEffect(() => {
    const controller = new AbortController();
    getTeam(projectId, controller.signal).then(setMembers).catch((error) => {
      if (!controller.signal.aborted) setProblem(errorText(error));
    });
    return () => controller.abort();
  }, [projectId]);

  async function saveInvitation(request: () => Promise<Invitation>) {
    setBusy(true);
    setProblem('');
    try {
      const { token, ...member } = await request();
      setInvite({ ...member, token });
      setCopied(false);
      setMembers((items) => [...(items ?? []).filter((item) => item.id !== member.id), member]
        .sort((left, right) => left.name.localeCompare(right.name, 'ru')));
      setName('');
    } catch (error) { setProblem(errorText(error)); }
    finally { setBusy(false); }
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (name.trim()) void saveInvitation(() => addMember(projectId, name.trim()));
  }

  return <section className="meeting-review" aria-labelledby="team-heading">
    <div className="section-intro"><span className="tile-icon"><Users size={22} /></span><div>
      <h2 id="team-heading">Команда проекта</h2><p>Пригласите участников, чтобы они видели назначения в разделе «Мои поручения».</p>
    </div></div>
    <form className="panel team-form" onSubmit={add}>
      <label htmlFor="member-name">Имя участника</label>
      <div className="team-form-row"><input id="member-name" value={name} onChange={(event) => setName(event.target.value)} maxLength={100} required />
        <button className="button primary" disabled={busy || !members || !name.trim()}><Plus size={17} />Добавить участника</button></div>
    </form>
    {problem && <p className="alert" role="alert">{problem}</p>}
    {!members && !problem && <p role="status">Загружаем команду…</p>}
    {invite && <div className="panel team-form">
      <label htmlFor="invite-url">Приглашение для {invite.name}</label>
      <div className="team-form-row"><input id="invite-url" readOnly value={inviteUrl} onFocus={(event) => event.target.select()} />
        <button type="button" className="button secondary" onClick={async () => {
          try { await navigator.clipboard.writeText(inviteUrl); setCopied(true); }
          catch { document.querySelector<HTMLInputElement>('#invite-url')?.select(); }
        }}><Link size={16} />{copied ? 'Ссылка скопирована' : 'Копировать ссылку'}</button></div>
      <p className="check-summary">Ссылка действует 7 дней. После подключения участник увидит назначения на странице «Мои поручения».</p>
    </div>}
    {!!members?.length && <ul className="panel team-list">{members.map((member) => <li key={member.id}>
      <div><strong>{member.name}</strong><p>{member.joined ? 'Подключён' : member.invited ? 'Ожидает подключения' : 'Без приглашения'}</p></div>
      {!member.joined && <button className="button secondary" disabled={busy}
        onClick={() => void saveInvitation(() => renewInvitation(projectId, member.id))}>{member.invited ? 'Обновить ссылку' : 'Пригласить'}</button>}
    </li>)}</ul>}
  </section>;
}

export function MyTasks({ invitation, onAccepted }: { invitation: string | null; onAccepted: () => void }) {
  const [tasks, setTasks] = useState<AssignedTask[] | null>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState('open');
  const [sort, setSort] = useState<BoardSort>('newest');

  useEffect(() => {
    if (invitation) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const loaded = await getMyTasks(controller.signal);
        if (!controller.signal.aborted) { setTasks(loaded); setProblem(''); }
      } catch (error) {
        if (!controller.signal.aborted) setProblem(errorText(error));
      }
      if (!controller.signal.aborted) timer = setTimeout(read, 5000);
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [invitation]);

  async function accept() {
    if (!invitation) return;
    setBusy(true);
    setProblem('');
    try { await acceptInvitation(invitation); onAccepted(); }
    catch (error) { setProblem(errorText(error)); }
    finally { setBusy(false); }
  }

  const visible = tasks?.filter((task) => filter === 'all' || (filter === 'open' ? ['new', 'in_progress'].includes(task.state) : filter === task.state))
    .sort((left, right) => compareBoardDates(left, right, sort) || left.id.localeCompare(right.id));
  return <div className="page">
    <div className="page-heading"><div><h1>{invitation ? 'Приглашение в команду' : 'Мои поручения'}</h1>
      <p>{invitation ? 'Примите приглашение в браузере, в котором будете смотреть назначения.' : 'Поручения, назначенные вам в проектах.'}</p></div></div>
    {invitation && <button className="button primary" disabled={busy} onClick={() => void accept()}>Принять приглашение</button>}
    {problem && <p className="alert" role="alert">{problem}</p>}
    {!invitation && !tasks && !problem && <p className="loading" role="status"><LoaderCircle size={18} className="spin" />Загружаем поручения…</p>}
    {!!tasks?.length && <div className="board-filters"><label>Статус<select value={filter} onChange={(event) => setFilter(event.target.value)}>
      <option value="open">Открытые</option><option value="all">Все статусы</option>
      {Object.entries(TASK_STATES).map(([state, label]) => <option key={state} value={state}>{label}</option>)}
    </select></label><BoardSortField sort={sort} onChange={setSort} /></div>}
    {visible?.length === 0 && <p className="panel decision-empty">{tasks?.length ? 'По выбранному статусу поручений нет.' : 'Вам пока ничего не назначили.'}</p>}
    {visible?.map((task) => <article className="panel project-check-card assigned-card" key={task.id}>
      <div className="section-intro"><span className="tile-icon"><ClipboardList size={20} /></span><div><h2>{task.action}</h2><p>{task.project}</p></div></div>
      <div className="project-check-tags"><span className="decision-status proposed">{TASK_STATES[task.state]}</span>
        {task.requires_review && <span className="decision-status disputed">Требует проверки</span>}
        <CreationDate item={task} />
        {task.overdue && <span className="decision-status disputed">Просрочено</span>}
        {task.due_on && <span>Срок · {displayDate(task.due_on)}</span>}</div>
    </article>)}
  </div>;
}
