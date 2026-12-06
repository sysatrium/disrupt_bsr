import { ArrowRight, AudioLines, ClipboardCheck, ClipboardList, History, ListRestart, LoaderCircle, Quote, ShieldCheck } from 'lucide-react';

const DEMO_CASES = [
  {
    section: 'repeats', name: 'Повторы', icon: ListRestart,
    result: 'Одна тема, три встречи',
    guide: 'Запустите «Найти повторы» и найдите ответ про десять тестовых заказов.',
    route: 'Найти повторяющийся вопрос',
  },
  {
    section: 'tasks', name: 'Поручения', icon: ClipboardList,
    result: 'Поручение без карточки в реестре',
    guide: 'Найдите памятку Марины без карточки CSV и просроченную задачу T-42.',
    route: 'Найти потерянное поручение',
  },
  {
    section: 'minutes', name: 'Протокол', icon: ClipboardCheck,
    result: 'Расхождения в черновике',
    guide: 'Добавьте контрольный черновик. Откройте «Новый протокол», выберите расшифровку и контрольный черновик, затем нажмите «Сверить черновик».',
    route: 'Сверить протокол с расшифровкой',
  },
  {
    section: 'decisions', name: 'Решения', icon: History,
    result: 'Действующее решение и его история',
    guide: 'Откройте географию пилота. Москва и Казань согласованы, Самара предложена.',
    route: 'Проследить, как менялось решение',
  },
  {
    section: 'claims', name: 'Утверждения', icon: ShieldCheck,
    result: 'Проверка фактов по документам',
    guide: 'Выберите новую расшифровку в фильтре «Источник». Сравните три вердикта по БК-11.',
    route: 'Проверить сказанное по документам',
  },
] as const;

type DemoCaseSection = (typeof DEMO_CASES)[number]['section'];

export function JudgingLanding({ creating, problem, onStart }: {
  creating: boolean;
  problem: string;
  onStart: () => void;
}) {
  return <div className="judging-page">
    <a className="skip-link" href="#main">К содержанию</a>
    <header className="judging-header judging-container">
      <a className="judging-brand" href="/" aria-label="Meeting Intelligence, главная">
        <span className="brand-mark"><AudioLines size={22} strokeWidth={2.2} aria-hidden="true" /></span>
        <span>Meeting Intelligence</span>
      </a>
      <a className="text-button judging-projects" href="/projects">Мои проекты <ArrowRight size={15} aria-hidden="true" /></a>
    </header>
    <main id="main" className="judging-main judging-container" tabIndex={-1}>
      <section className="judging-intro" aria-labelledby="judging-title">
        <h1 id="judging-title">От встречи к проверяемым решениям</h1>
        <p>Агент разбирает расшифровки и документы проекта. Каждый вывод можно проверить по исходной реплике или документу.</p>
        <div className="judging-actions">
          <button className="button primary" disabled={creating} onClick={onStart}>
            {creating ? <><LoaderCircle className="spin" size={17} aria-hidden="true" />Создаём демопроект…</> : <>Начать демо <ArrowRight size={17} aria-hidden="true" /></>}
          </button>
          <span>На учебных данных</span>
        </div>
        {problem && <p className="alert" role="alert">{problem}</p>}
      </section>
      <section className="judging-cases" aria-labelledby="judging-cases-title">
        <h2 id="judging-cases-title">Пять кейсов в демо</h2>
        <ul className="judging-case-list">
          {DEMO_CASES.map(({ icon: Icon, section, name, result }) => <li key={section}>
            <Icon size={20} aria-hidden="true" />
            <strong>{name}</strong>
            <span>{result}</span>
          </li>)}
        </ul>
      </section>
      <figure className="judging-example" aria-labelledby="judging-example-title">
        <figcaption id="judging-example-title"><Quote size={17} aria-hidden="true" /> Пример из демо «Запуск пилота»</figcaption>
        <p className="judging-example-claim">«Этим же решением БК-11 одобрили 1 млн ₽ на полный запуск»</p>
        <div className="judging-proof">
          <span className="decision-status disputed">Противоречит</span>
          <blockquote>«Средства выделены только на пилот»</blockquote>
          <cite>Решение БК-11 · строка 6</cite>
        </div>
      </figure>
    </main>
  </div>;
}

export function DemoCaseGuide({ section, onOpen }: {
  section: string;
  onOpen: (section: DemoCaseSection) => void;
}) {
  const active = DEMO_CASES.find((item) => item.section === section);

  return <div className="demo-case-guide">
    {active && <p>{active.guide}</p>}
    <details>
      <summary>Маршрут по пяти кейсам</summary>
      <ul>
        {DEMO_CASES.map((item) => <li key={item.section}>
          <button className="text-button" onClick={() => onOpen(item.section)}>{item.route} <ArrowRight size={13} aria-hidden="true" /></button>
        </li>)}
      </ul>
    </details>
  </div>;
}
