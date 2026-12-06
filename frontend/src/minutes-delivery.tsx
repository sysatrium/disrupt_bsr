import { AudioLines, Check, Clipboard, Download, Link2, LoaderCircle } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { finalizeMinutes, getMinutesDelivery, getSharedMinutes, issueMinutesShare, revokeMinutesShare } from './api';
import type { MinutesDelivery, MinutesView, PublishedCitation, PublishedMinutes } from './api';

const meetingFormat = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'long', timeZone: 'UTC' });

function citationLabel(citation: PublishedCitation) {
  const { document_name, line_from, line_to } = citation;
  return line_from === line_to ? `${document_name} · строка ${line_from}` : `${document_name} · строки ${line_from}–${line_to}`;
}

function protocolText(minutes: PublishedMinutes) {
  const heading = ['Согласованный протокол', `Версия ${minutes.version}`];
  if (minutes.meeting_date) heading.push(meetingFormat.format(new Date(minutes.meeting_date)));
  const sections = minutes.lines.map(({ number, text, citation }) => citation
    ? `${number}. ${text}\n   ${citationLabel(citation)}\n${citation.quote.split('\n').map((line) => `   > ${line}`).join('\n')}`
    : `${number}. ${text}`);
  return `${heading.join(' · ')}\n\n${sections.join('\n\n')}\n`;
}

export async function copyPublishedMinutes(load: () => Promise<PublishedMinutes>) {
  const clipboard = navigator.clipboard;
  if (!clipboard) throw new Error('Буфер обмена недоступен.');
  if (typeof ClipboardItem === 'function' && clipboard.write) {
    const text = load().then((minutes) => new Blob([protocolText(minutes)], { type: 'text/plain' }));
    await clipboard.write([new ClipboardItem({ 'text/plain': text })]);
    return;
  }
  await clipboard.writeText(protocolText(await load()));
}

function downloadProtocol(minutes: PublishedMinutes) {
  const url = URL.createObjectURL(new Blob([protocolText(minutes)], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `протокол-версия-${minutes.version}.txt`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function message(error: unknown) {
  return error instanceof Error ? error.message : 'Не удалось выполнить действие. Попробуйте ещё раз.';
}

export function MinutesDeliveryPanel({ projectId, review, voting, onApproval }: {
  projectId: string; review: MinutesView; voting: boolean; onApproval: (review: MinutesView) => void;
}) {
  const [delivery, setDelivery] = useState<MinutesDelivery | null>(null);
  const [working, setWorking] = useState(false);
  const [issue, setIssue] = useState('');
  const [feedback, setFeedback] = useState('');
  const [shareUrl, setShareUrl] = useState('');
  const [refresh, setRefresh] = useState(0);
  const linkField = useRef<HTMLInputElement>(null);
  const pending = review.changes.length - review.actions.length;

  useEffect(() => {
    if (!review.finalized_at) return;
    const controller = new AbortController();
    getMinutesDelivery(projectId, review.id, controller.signal).then(setDelivery).catch((error) => {
      if (!controller.signal.aborted) setIssue(message(error));
    });
    return () => controller.abort();
  }, [projectId, review.id, review.finalized_at, refresh]);

  async function run(action: () => Promise<void>) {
    if (working) return;
    setWorking(true);
    setIssue('');
    setFeedback('');
    try { await action(); }
    catch (error) { setIssue(message(error)); }
    finally { setWorking(false); }
  }

  async function issueLink() {
    const { token } = await issueMinutesShare(projectId, review.id);
    setShareUrl(`${window.location.origin}/shared-minutes#${token}`);
    setDelivery((current) => current && { ...current, share_active: true });
    setFeedback('Ссылка готова для отправки.');
  }

  async function revokeLink() {
    await revokeMinutesShare(projectId, review.id);
    setShareUrl('');
    setDelivery((current) => current && { ...current, share_active: false });
    setFeedback('Ссылка отозвана.');
  }

  async function copy(value: string, isLink = false) {
    try {
      await navigator.clipboard.writeText(value);
      setFeedback(isLink ? 'Ссылка скопирована.' : 'Протокол скопирован.');
    } catch {
      if (isLink) {
        linkField.current?.focus();
        linkField.current?.select();
        setFeedback('Скопируйте выделенную ссылку.');
      } else {
        setIssue('Не удалось скопировать протокол. Его можно скачать.');
      }
    }
  }

  return <section className="panel minutes-delivery" aria-labelledby="delivery-heading">
    <div className="minutes-delivery-head">
      <div><h3 id="delivery-heading">Рассылка протокола</h3>
        {!review.finalized_at && <p>{pending > 0 ? 'Примите или отклоните все правки, чтобы согласовать протокол.' : 'Согласование фиксирует эту версию для рассылки.'}</p>}
      </div>
      {!review.finalized_at && <button className="button primary" disabled={working || voting || pending > 0}
        onClick={() => run(async () => onApproval(await finalizeMinutes(projectId, review.id, review.version)))}><Check size={17} />Согласовать протокол</button>}
      {review.finalized_at && <span className="decision-status confirmed">Согласован · версия {review.version}</span>}
    </div>
    {review.finalized_at && !delivery && !issue && <p role="status" className="minutes-delivery-pending"><LoaderCircle size={16} className="spin" /> Готовим версию для рассылки…</p>}
    {delivery && <>
      <div className="minutes-delivery-actions">
        <button className="button primary" disabled={working} onClick={() => run(() => copy(protocolText(delivery.minutes)))}><Clipboard size={17} />Скопировать протокол</button>
        <button className="button secondary" onClick={() => downloadProtocol(delivery.minutes)}><Download size={17} />Скачать TXT</button>
      </div>
      <div className="minutes-link">
        <h4>Ссылка для просмотра</h4>
        <p>{delivery.share_active ? 'Вы можете отозвать ссылку. Новая ссылка заменит прежнюю.' : 'Получатель увидит протокол и его цитаты на отдельной странице.'}</p>
        {shareUrl && <div className="team-form-row">
          <input ref={linkField} aria-label="Ссылка на протокол" value={shareUrl} readOnly onFocus={(event) => event.target.select()} />
          <button className="button secondary" disabled={working} onClick={() => run(() => copy(shareUrl, true))}><Clipboard size={16} />Скопировать ссылку</button>
        </div>}
        <div className="minutes-delivery-actions">
          <button className="button secondary" disabled={working} onClick={() => run(issueLink)}><Link2 size={17} />{delivery.share_active ? 'Заменить ссылку' : 'Создать ссылку'}</button>
          {delivery.share_active && <button className="text-button" disabled={working} onClick={() => run(revokeLink)}>Отозвать ссылку</button>}
        </div>
      </div>
    </>}
    {feedback && <p role="status">{feedback}</p>}
    {issue && <div className="alert" role="alert">{issue} {review.finalized_at && !delivery && <button className="text-button" onClick={() => { setIssue(''); setRefresh((stamp) => stamp + 1); }}>Повторить</button>}</div>}
  </section>;
}

export function SharedMinutes() {
  const [minutes, setMinutes] = useState<PublishedMinutes | null>(null);
  const [issue, setIssue] = useState('');

  useEffect(() => {
    let active: AbortController | undefined;
    function load() {
      active?.abort();
      setMinutes(null);
      setIssue('');
      const token = window.location.hash.slice(1);
      if (!/^[\w-]{43}$/.test(token)) {
        setIssue('Ссылка на протокол недоступна.');
        return;
      }
      const controller = new AbortController();
      active = controller;
      getSharedMinutes(token, controller.signal).then((value) => {
        if (!controller.signal.aborted) setMinutes(value);
      }).catch((error) => {
        if (!controller.signal.aborted) setIssue(message(error));
      });
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted) load();
    }
    load();
    window.addEventListener('hashchange', load);
    window.addEventListener('pageshow', restore);
    return () => {
      active?.abort();
      window.removeEventListener('hashchange', load);
      window.removeEventListener('pageshow', restore);
    };
  }, []);

  return <main className="shared-minutes">
    <header className="shared-minutes-brand"><span className="brand-mark"><AudioLines size={22} /></span>Meeting Intelligence</header>
    {issue ? <section className="panel shared-minutes-document"><h1>{issue}</h1><p>Запросите актуальную ссылку у организатора встречи.</p></section>
      : minutes ? <article className="panel shared-minutes-document">
        <div className="shared-minutes-meta"><span className="decision-status confirmed">Только просмотр</span><span>Версия {minutes.version}</span></div>
        <h1>Согласованный протокол</h1>
        {minutes.meeting_date && <p>Встреча {meetingFormat.format(new Date(minutes.meeting_date))}</p>}
        <ol className="shared-minutes-lines">{minutes.lines.map(({ number, text, citation }) => <li key={number} value={number}>
          <p>{text}</p>
          {citation && <figure className="review-citation"><blockquote>{citation.quote}</blockquote><figcaption>{citationLabel(citation)}</figcaption></figure>}
        </li>)}</ol>
      </article> : <p className="minutes-delivery-pending" role="status"><LoaderCircle size={18} className="spin" /> Загружаем протокол…</p>}
  </main>;
}
