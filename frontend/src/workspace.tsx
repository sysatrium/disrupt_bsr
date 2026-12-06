import * as Dialog from '@radix-ui/react-dialog';
import { ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUpRight, AudioLines, Check, ChevronRight, CircleAlert, CircleHelp, ClipboardCheck, ClipboardList, FileText, Folder, FolderOpen, History, Layers3, ListRestart, LoaderCircle, Plus, ScanText, Settings, ShieldCheck, Sparkles, Trash2, Upload, X } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { addDemoMaterial, createProject, deleteSource, getProjectRuns, getProjects, getSource, getSources, resetDemo, startDemo, uploadSource } from './api';
import type { Finding, MinutesSummary, Project, ProjectRun, Source, SourceDeletion, SourceDetail, SourceKind, Status } from './api';
import { Decisions } from './decisions';
import { Minutes, MinutesForm, Repeats } from './meeting-review';
import { Claims, Tasks } from './project-checks';
import { MyTasks, Team } from './team';
import { Questions } from './questions';
import { DemoCaseGuide, JudgingLanding } from './judging';
import './judging.css';

const STATUS_TEXT: Record<Status, string> = {
  queued: 'В очереди', running: 'Анализируется', complete: 'Готово', failed: 'Ошибка',
};
const KIND_TEXT: Record<Finding['kind'], string> = {
  action: 'Поручение', decision: 'Решение', question: 'Открытый вопрос', fact: 'Факт',
};
const SOURCE_KINDS: Record<SourceKind, string> = {
  note: 'Заметка', document: 'Документ', minutes: 'Протокол', transcript: 'Расшифровка', decision: 'Решение',
  correspondence: 'Переписка', task_register: 'Реестр задач', minutes_draft: 'Черновик протокола',
};
const UPLOAD_FORMATS: Record<string, { bytes: number; label: string }> = {
  '.txt': { bytes: 32 * 1024, label: '32 КБ' },
  '.md': { bytes: 128 * 1024, label: '128 КБ' },
  '.csv': { bytes: 128 * 1024, label: '128 КБ' },
  '.docx': { bytes: 5 * 1024 * 1024, label: '5 МБ' },
  '.pptx': { bytes: 5 * 1024 * 1024, label: '5 МБ' },
  '.xls': { bytes: 5 * 1024 * 1024, label: '5 МБ' },
};

function sourceExtension(name: string) {
  return /\.[^.]+$/.exec(name.toLowerCase())?.[0] ?? '';
}

function defaultSourceKind(name: string): SourceKind {
  return sourceExtension(name) === '.txt' ? 'note' : 'document';
}
const DEMO_TEXT = `Рабочая встреча по запуску пилота
Дата: 19 ноября 2026 года

Ирина: Согласовали первый этап пилота в Москве и Казани.
Вера: Я подготовлю отчёт о тестовых заказах до 24 ноября.
Денис: Предлагаю обсудить Самару после первых результатов. Решения по Самаре пока нет.
Ирина: На пилот выделен бюджет 1 000 000 ₽ по решению БК-11.
`;

const dateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long' });
const meetingDateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', timeZone: 'UTC' });

function dateLabel(date: string) {
  return (date.length === 10 ? meetingDateFormat : dateFormat).format(new Date(date));
}

const WORKSPACE_TABS = [
  { section: 'sources', label: 'Источники', icon: FileText },
  { section: 'decisions', label: 'Решения', icon: History },
  { section: 'repeats', label: 'Повторы', icon: ListRestart },
  { section: 'minutes', label: 'Протокол', icon: ClipboardCheck },
  { section: 'tasks', label: 'Поручения', icon: ClipboardList },
  { section: 'questions', label: 'Открытые вопросы', icon: CircleHelp },
  { section: 'claims', label: 'Утверждения', icon: ShieldCheck },
  { section: 'settings', label: 'Настройки', icon: Settings },
  { section: 'runs', label: 'Журнал', icon: ListRestart },
] as const;
type WorkspaceSection = (typeof WORKSPACE_TABS)[number]['section'];

function route() {
  const [, resource, project, section, item] = window.location.pathname.split('/');
  const activeSection = WORKSPACE_TABS.find((tab) => tab.section === section)?.section ?? 'sources';
  return {
    landing: !resource,
    project: resource === 'projects' ? project : undefined, section: activeSection,
    source: activeSection === 'sources' ? item : undefined, review: activeSection === 'minutes' ? item : undefined,
    board: resource === 'my-tasks' || resource === 'invite', invitation: resource === 'invite' ? window.location.hash.slice(1) : null,
  };
}

function routeTo(project?: string, section: WorkspaceSection = 'sources', item?: string, fragment = '') {
  if (!project) return '/projects';
  if (section === 'sources' && !item) return `/projects/${project}`;
  return `/projects/${project}/${section}${item ? `/${item}${fragment}` : ''}`;
}

function formatError(error: unknown) {
  return error instanceof Error ? error.message : 'Произошла ошибка. Попробуйте ещё раз.';
}

function Alert({ children }: { children: ReactNode }) {
  return <div className="alert" role="alert"><CircleAlert size={18} /><div>{children}</div></div>;
}

function Chip({ status }: { status: Status }) {
  return <span className={`chip ${status}`}><span />{STATUS_TEXT[status]}</span>;
}

function Modal({ open, onOpen, title, description, children }: {
  open: boolean; onOpen: (value: boolean) => void; title: string; description: string; children: ReactNode;
}) {
  return <Dialog.Root open={open} onOpenChange={onOpen}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content">
        <Dialog.Title className="dialog-title">{title}</Dialog.Title>
        <Dialog.Description className="dialog-description">{description}</Dialog.Description>
        {children}
        <Dialog.Close asChild><button className="icon-button dialog-close" aria-label="Закрыть"><X size={20} /></button></Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

function ProjectForm({ onCreated }: { onCreated: (project: Project) => void }) {
  const [title, setTitle] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!title.trim() || sending) return;
    setSending(true);
    setError('');
    try { onCreated(await createProject(title.trim())); }
    catch (error) { setError(formatError(error)); setSending(false); }
  }

  return <form className="project-form" onSubmit={submit}>
    <label htmlFor="project-title">Название</label>
    <input id="project-title" autoComplete="off" maxLength={80} value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Например, Запуск пилота" required />
    {error && <Alert>{error}</Alert>}
    <button className="button primary" disabled={!title.trim() || sending}>{sending && <LoaderCircle className="spin" size={17} />}Создать проект</button>
  </form>;
}

export function App() {
  const [page, setPage] = useState(route);
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [problem, setProblem] = useState('');
  const [retry, setRetry] = useState(0);
  const [creating, setCreating] = useState(false);
  const [creatingDemo, setCreatingDemo] = useState(false);
  const [demoProblem, setDemoProblem] = useState('');
  const [resetProjectId, setResetProjectId] = useState('');
  const demoKey = useRef<string | null>(null);
  const project = projects?.find((item) => item.id === page.project);

  useEffect(() => {
    const onPop = () => setPage(route());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  useEffect(() => {
    if (page.landing) return;
    const controller = new AbortController();
    getProjects(controller.signal).then(setProjects).catch((error) => {
      if (!controller.signal.aborted) setProblem(formatError(error));
    });
    return () => controller.abort();
  }, [page.landing, retry]);

  function navigate(projectId?: string, section?: WorkspaceSection, item?: string, fragment = '') {
    const target = routeTo(projectId, section, item, fragment);
    setResetProjectId('');
    if (window.location.pathname + window.location.search + window.location.hash !== target) window.history.pushState(null, '', target);
    setPage(route());
  }

  function showMyTasks(replace = false) {
    setResetProjectId('');
    if (replace) window.history.replaceState(null, '', '/my-tasks');
    else if (window.location.pathname !== '/my-tasks') window.history.pushState(null, '', '/my-tasks');
    setPage(route());
  }

  async function createDemo() {
    if (creatingDemo) return;
    if (!demoKey.current) demoKey.current = crypto.randomUUID();
    setCreatingDemo(true);
    setDemoProblem('');
    try {
      const initialProjects = projects ?? await getProjects();
      const created = await startDemo(demoKey.current);
      setProjects((current) => [created, ...(current ?? initialProjects).filter((item) => item.id !== created.id)]);
      demoKey.current = null;
      navigate(created.id);
    } catch (failure) { setDemoProblem(formatError(failure)); }
    finally { setCreatingDemo(false); }
  }

  if (page.landing) return <JudgingLanding creating={creatingDemo} problem={demoProblem} onStart={createDemo} />;

  return <div className="app-shell">
    <a href="#main" className="skip-link">К содержанию</a>
    <aside className="sidebar">
      <a className="brand" href="/" aria-label="Meeting Intelligence, главная">
        <span className="brand-mark"><AudioLines size={22} strokeWidth={2.2} /></span>
        <span>Meeting<br />Intelligence</span>
      </a>
      <nav className="project-nav" aria-label="Проекты">
        <div className="nav-header"><span>Проекты</span><button className="icon-button sidebar-add" aria-label="Новый проект" onClick={() => setCreating(true)} disabled={!projects}><Plus size={19} /></button></div>
        <button className={`nav-item ${!page.project && !page.board ? 'current' : ''}`} onClick={() => navigate()} aria-current={!page.project && !page.board ? 'page' : undefined}><Layers3 size={17} />Все проекты</button>
        <button className={`nav-item ${page.board ? 'current' : ''}`} onClick={() => showMyTasks()} aria-current={page.board ? 'page' : undefined}><ClipboardList size={17} />Мои поручения</button>
        {(projects ?? []).map((item) => <button key={item.id} className={`nav-item ${project?.id === item.id ? 'current' : ''}`} onClick={() => navigate(item.id)} aria-current={project?.id === item.id ? 'page' : undefined}><Folder size={17} /><span title={item.title}>{item.title}</span></button>)}
      </nav>
      <div className="sidebar-footer"><div className="avatar">Г</div><div><strong>Гостевой доступ</strong><small>Проекты в этом браузере</small></div></div>
    </aside>
    <main id="main" className="main-shell" tabIndex={-1}>
      <header className="topbar">
        <button onClick={() => navigate()}>Проекты</button>
        {project && <><ChevronRight size={14} /><span aria-current="page">{project.title}</span></>}
        <button className="topbar-my-tasks" onClick={() => showMyTasks()}>Мои поручения</button>
        <span className="topbar-caption"><span />Рабочее пространство</span>
      </header>
      {problem && <div className="page"><Alert>{problem} <button className="text-button" onClick={() => { setProblem(''); setRetry((value) => value + 1); }}>Повторить</button></Alert></div>}
      {!problem && !projects && <div className="page loading" role="status"><LoaderCircle className="spin" size={20} />Загружаем проекты…</div>}
      {projects && page.project && !project && <div className="page"><Alert>Этот проект недоступен в текущем сеансе. <button className="text-button" onClick={() => navigate()}>К проектам</button></Alert></div>}
      {projects && page.board && <MyTasks invitation={page.invitation} onAccepted={() => showMyTasks(true)} />}
      {projects && !page.project && !page.board && <div className="page">
        <div className="page-heading"><div><h1>Проекты</h1><p>Загружайте рабочие документы и проверяйте выводы по источникам.</p></div><button className="button secondary" onClick={() => setCreating(true)}><Plus size={19} />Новый проект</button></div>
        <section className="demo-callout panel" aria-label="Учебный проект">
          <span className="tile-icon"><Sparkles size={22} /></span>
          <div><h2>Запуск пилота</h2><p>Шесть учебных источников. Посмотрите, как менялась география пилота и что команда согласовала.</p></div>
          <button className="button primary" onClick={createDemo} disabled={creatingDemo}>{creatingDemo ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}{creatingDemo ? 'Создаём демопроект…' : 'Начать демо'}</button>
        </section>
        {demoProblem && <Alert>{demoProblem}</Alert>}
        {projects.length === 0 ? <div className="landing-empty">
          <div className="empty-illustration" aria-hidden="true"><div className="illustration-back"><FileText size={28} /></div><div className="illustration-front"><FolderOpen size={36} /></div><Sparkles className="illustration-spark" size={24} /></div>
          <h2>Начните с первого проекта</h2><p>У каждого проекта будут свои документы и результаты анализа.</p><button className="button primary" onClick={() => setCreating(true)}>Создать проект<ArrowRight size={17} /></button>
        </div> : <div className="projects-grid">{projects.map((item) => <button className="project-card" key={item.id} onClick={() => navigate(item.id)}><span className="tile-icon"><FolderOpen size={22} /></span><span className="project-card-label"><strong>{item.title}</strong><small>{item.demo_package ? `Демо · ${dateLabel(item.created_at)}` : `Создан ${dateLabel(item.created_at)}`}</small></span><ArrowUpRight size={18} className="project-arrow" /></button>)}</div>}
      </div>}
      {project && <Workspace key={`${project.id}-${project.generation}`} project={project} sourceId={page.source} section={page.section} reviewId={page.review}
        openSource={(source, fragment) => navigate(project.id, 'sources', source, fragment)}
        openSection={(section, item) => navigate(project.id, section, item)}
        resetComplete={updated => {
          setProjects((current) => current?.map((item) => item.id === updated.id ? updated : item) ?? null);
          navigate(updated.id);
          setResetProjectId(updated.id);
        }} resetNotice={resetProjectId === project.id} />}
    </main>
    <Modal open={creating} onOpen={setCreating} title="Новый проект" description="Документы и результаты будут храниться в этом проекте.">
      {creating && <ProjectForm onCreated={(created) => { setProjects((current) => [created, ...(current ?? [])]); setCreating(false); navigate(created.id); }} />}
    </Modal>
  </div>;
}

function UploadForm({ projectId, fixedKind, onUploaded }: { projectId: string; fixedKind?: SourceKind; onUploaded: (source: Source) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const fieldId = useId();
  const [selection, setSelection] = useState<{ file: File; key: string } | null>(null);
  const [error, setError] = useState('');
  const [dragging, setDragging] = useState(false);
  const [sending, setSending] = useState(false);
  const [kind, setKind] = useState<SourceKind>(fixedKind ?? 'note');
  const [meetingDate, setMeetingDate] = useState('');

  function selectFile(file?: File) {
    if (!file || sending) return;
    setError('');
    const extension = sourceExtension(file.name);
    const format = UPLOAD_FORMATS[extension];
    if (!format || !file.size) {
      setSelection(null);
      setError('Выберите непустой файл .txt, .md, .csv, .docx, .pptx или .xls.');
      return;
    }
    if (file.size > format.bytes) {
      setSelection(null);
      setError(`Файл ${extension} должен быть не больше ${format.label}.`);
      return;
    }
    if (!fixedKind && (!selection || kind === defaultSourceKind(selection.file.name) || (kind === 'task_register' && extension !== '.csv'))) {
      setKind(defaultSourceKind(file.name));
    }
    setSelection({ file, key: crypto.randomUUID() });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!selection || sending) return;
    setSending(true);
    setError('');
    try { onUploaded(await uploadSource(projectId, selection.file, selection.key, kind, meetingDate)); }
    catch (error) { setError(formatError(error)); }
    finally { setSending(false); }
  }

  return <form className="upload-form" onSubmit={submit}>
    <input ref={input} type="file" accept={Object.keys(UPLOAD_FORMATS).join(',')} className="sr-only" tabIndex={-1} aria-label="Файл источника" onChange={(event) => { selectFile(event.target.files?.[0]); event.target.value = ''; }} />
    <div className={`drop-zone ${dragging ? 'dragging' : ''} ${selection ? 'chosen' : ''}`}
      onDragOver={(event) => { event.preventDefault(); if (!sending) setDragging(true); }}
      onDragLeave={() => setDragging(false)} onDrop={(event) => { event.preventDefault(); setDragging(false); if (event.dataTransfer.files.length > 1) { setError('Загружайте по одному файлу.'); return; } selectFile(event.dataTransfer.files[0]); }}>
      <div className="upload-icon">{selection ? <FileText size={24} /> : <Upload size={24} />}</div>
      {selection ? <><strong className="selected-file" title={selection.file.name}>{selection.file.name}</strong><button type="button" className="text-button" onClick={() => input.current?.click()} disabled={sending}>Заменить файл</button></> : <><strong>Перетащите файл сюда</strong><button type="button" className="button secondary" onClick={() => input.current?.click()}>Выбрать файл</button><small>TXT, MD, CSV, DOCX, PPTX, XLS</small></>}
    </div>
    {selection && <div className="upload-metadata">
      <div>
        <label htmlFor={`${fieldId}-kind`}>Тип источника</label>
        <select id={`${fieldId}-kind`} value={kind} onChange={(event) => { setKind(event.target.value as SourceKind); setSelection({ ...selection, key: crypto.randomUUID() }); }} disabled={sending || fixedKind !== undefined}>
          {(Object.keys(SOURCE_KINDS) as SourceKind[]).filter((value) => value !== 'task_register' || sourceExtension(selection.file.name) === '.csv').map((value) => <option key={value} value={value}>{SOURCE_KINDS[value]}</option>)}
        </select>
      </div>
      <div>
        <label htmlFor={`${fieldId}-date`}>Дата встречи</label>
        <input id={`${fieldId}-date`} type="date" value={meetingDate} onChange={(event) => { setMeetingDate(event.target.value); setSelection({ ...selection, key: crypto.randomUUID() }); }} disabled={sending} />
      </div>
    </div>}
    {error && <Alert>{error}</Alert>}
    <div className="upload-controls">
      <button type="button" className="text-button" disabled={sending} onClick={() => selectFile(new File([DEMO_TEXT], 'Встреча по запуску пилота.txt', { type: 'text/plain' }))}><ArrowDownToLine size={16} />Взять учебный файл</button>
      {selection && <button className="button primary" disabled={sending}>{sending ? <LoaderCircle size={17} className="spin" /> : <Sparkles size={17} />}Загрузить и проанализировать</button>}
    </div>
    <p className="upload-note">Текст обрабатывает DeepSeek. Для демо используйте учебные материалы.</p>
  </form>;
}

function DemoResetPanel({ project, onReset }: { project: Project; onReset: (updated: Project) => void }) {
  const [show, setShow] = useState(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState('');

  async function restoreDemo() {
    if (pending) return;
    setPending(true);
    setProblem('');
    try { onReset(await resetDemo(project)); }
    catch (error) { setProblem(formatError(error)); setPending(false); }
  }

  return <section className="panel demo-reset-panel" aria-labelledby="demo-reset-heading">
    <div><h2 id="demo-reset-heading">Сброс демопроекта</h2><p>Заново загрузить начальный учебный комплект.</p></div>
    <button className="button secondary" onClick={() => { setProblem(''); setShow(true); }}>Сбросить демо</button>
    <Modal open={show} onOpen={(open) => { if (!pending) setShow(open); }} title="Сбросить демопроект?"
      description={`В проекте «${project.title}» будут удалены загруженные файлы, результаты и назначения. Начальные учебные материалы и состав команды будут восстановлены.`}>
      {problem && <Alert>{problem}</Alert>}
      <div className="demo-reset-actions">
        <button className="button secondary" disabled={pending} onClick={() => setShow(false)}>Отмена</button>
        <button className="button danger" disabled={pending} onClick={() => void restoreDemo()}>
          {pending ? 'Сбрасываем демо…' : 'Сбросить демопроект'}</button>
      </div>
    </Modal>
  </section>;
}

function Workspace({ project, sourceId, section, reviewId, openSource, openSection, resetComplete, resetNotice }: {
  project: Project; sourceId?: string; section: WorkspaceSection; reviewId?: string;
  openSource: (id?: string, fragment?: string) => void; openSection: (section: WorkspaceSection, item?: string) => void;
  resetComplete: (updated: Project) => void; resetNotice: boolean;
}) {
  const [sources, setSources] = useState<Source[] | null>(null);
  const [problem, setProblem] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [minutesMode, setMinutesMode] = useState<'picker' | 'upload' | null>(null);
  const [preferredMinutesSource, setPreferredMinutesSource] = useState('');
  const [minutesCreated, setMinutesCreated] = useState({ version: 0, count: 0 });
  const [demoUploading, setDemoUploading] = useState(false);
  const [materialProblem, setMaterialProblem] = useState('');
  const [deletion, setDeletion] = useState<{ name: string; result: SourceDeletion } | null>(null);
  const transcriptAdded = sources?.some((item) => item.name === '07-transcript.txt');
  const draftAdded = sources?.some((item) => item.name === '08-draft.txt');
  const showingSources = section === 'sources';
  const showingMinutes = section === 'minutes';

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await getSources(project.id, controller.signal);
        if (controller.signal.aborted) return;
        setSources(data);
        setProblem('');
        if (data.some((item) => item.status === 'queued' || item.status === 'running')) timer = setTimeout(load, 1800);
      } catch (error) { if (!controller.signal.aborted) setProblem(formatError(error)); }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [project.id, refresh]);

  function rememberSource(source: Source) {
    setSources((items) => [source, ...(items ?? []).filter((item) => item.id !== source.id)]);
    setRefresh((stamp) => stamp + 1);
  }

  function uploaded(source: Source) {
    rememberSource(source);
    setUploading(false);
    openSource(source.id);
  }

  function uploadedForMinutes(source: Source) {
    rememberSource(source);
    setPreferredMinutesSource(source.id);
    setMinutesMode('picker');
  }

  function openMinutesPicker() {
    setPreferredMinutesSource('');
    setMinutesMode('picker');
  }

  function showCreatedMinutes(reviews: MinutesSummary[]) {
    setMinutesCreated((previous) => ({ version: previous.version + 1, count: reviews.length }));
    setMinutesMode(null);
    openSection('minutes', reviews.length === 1 ? reviews[0].id : undefined);
  }

  function sourceDeleted(name: string, result: SourceDeletion) {
    setSources((items) => items?.filter((item) => item.id !== result.id) ?? null);
    setDeletion({ name, result });
    openSource();
    setRefresh((stamp) => stamp + 1);
  }

  async function addMaterial(kind: 'transcript' | 'minutes_draft') {
    if (demoUploading) return;
    setDemoUploading(true);
    setMaterialProblem('');
    try {
      const material = await addDemoMaterial(project.id, kind);
      rememberSource(material);
      if (showingSources) openSource(material.id);
    } catch (failure) { setMaterialProblem(formatError(failure)); }
    finally { setDemoUploading(false); }
  }

  return <div className="page workspace">
    <div className="page-heading">
      <div><h1>{project.title}</h1><p>Источники и проверяемые выводы по проекту</p></div>
      {showingMinutes ? <button className="button primary" disabled={!sources} onClick={openMinutesPicker}><Plus size={19} />Новый протокол</button>
        : (!!sources?.length || !showingSources) && <button className="button primary" onClick={() => setUploading(true)}><Plus size={19} />Добавить источник</button>}
    </div>
    <nav className="workspace-tabs" aria-label="Разделы проекта">
      {WORKSPACE_TABS.map(({ section: tab, label, icon: Icon }) => <button key={tab} className={section === tab ? 'active' : ''}
        onClick={() => openSection(tab)} aria-current={section === tab ? 'page' : undefined}><Icon size={17} />{label}</button>)}
    </nav>
    {project.demo_package && sources && <section className="demo-materials" aria-label="Учебные материалы">
      <div>
        <strong>{transcriptAdded ? 'Материалы демо' : 'Проверьте новую встречу'}</strong>
        <small>{transcriptAdded ? `${sources.filter((item) => item.status === 'complete').length} из ${sources.length} источников обработано` : 'Добавьте учебную расшифровку и проверьте, что агент найдёт в пяти разделах.'}</small>
      </div>
      <div className="demo-actions">
        <button className={transcriptAdded ? 'button secondary' : 'button primary'} disabled={demoUploading || transcriptAdded} onClick={() => addMaterial('transcript')}>{transcriptAdded ? <Check size={16} /> : <Plus size={16} />}{transcriptAdded ? 'Расшифровка добавлена' : 'Добавить новую расшифровку'}</button>
        <button className="button secondary" disabled={demoUploading || draftAdded} onClick={() => addMaterial('minutes_draft')}>{draftAdded ? <Check size={16} /> : <Plus size={16} />}{draftAdded ? 'Черновик добавлен' : 'Добавить контрольный черновик'}</button>
      </div>
      <DemoCaseGuide section={section} onOpen={openSection} />
    </section>}
    {materialProblem && <Alert>{materialProblem}</Alert>}
    {showingSources && deletion && <div className="decision-notice" role="status">
      <p>«{deletion.name}» удалён.{deletion.result.rebuilds.length > 0 && ' Затронутые результаты поставлены в очередь на обновление.'}
        {deletion.result.invalidated_reviews > 0 && ' Связанные сверки протоколов сняты.'}</p>
      <button className="text-button" onClick={() => openSection('runs')}>Открыть журнал <ArrowRight size={14} /></button>
    </div>}
    {showingSources && resetNotice && <p className="decision-notice" role="status">Демопроект сброшен. Начальные материалы поставлены в очередь.</p>}
    {problem && <Alert>{problem} <button className="text-button" onClick={() => setRefresh((stamp) => stamp + 1)}>Повторить</button></Alert>}
    {section === 'decisions' && <Decisions key={refresh} projectId={project.id} onSource={openSource} />}
    {section === 'repeats' && sources && <Repeats projectId={project.id} sourceCount={sources.filter((item) => ['note', 'minutes', 'transcript'].includes(item.kind)).length} onSource={openSource} />}
    {showingMinutes && sources && <>
      {minutesCreated.count > 1 && !reviewId && <p className="decision-notice" role="status">Протоколы по выбранным расшифровкам доступны в списке. Новые обрабатываются в фоне.</p>}
      <Minutes projectId={project.id} sources={sources} reviewId={reviewId} creationVersion={minutesCreated.version}
        openReview={(item) => openSection('minutes', item)} onSource={openSource} />
      <Modal open={minutesMode !== null} onOpen={(open) => { if (!open) setMinutesMode(null); }}
        title={minutesMode === 'upload' ? 'Загрузить расшифровку' : 'Новый протокол'}
        description={minutesMode === 'upload' ? 'Файл появится в списке расшифровок этого проекта.' : 'Выберите одну или несколько расшифровок проекта.'}>
        {minutesMode === 'picker' && <MinutesForm projectId={project.id} sources={sources} preferredSource={preferredMinutesSource}
          onCreated={showCreatedMinutes} onUpload={() => setMinutesMode('upload')} />}
        {minutesMode === 'upload' && <>
          <UploadForm projectId={project.id} fixedKind="transcript" onUploaded={uploadedForMinutes} />
          <button type="button" className="text-button" onClick={() => setMinutesMode('picker')}><ArrowLeft size={16} />К списку расшифровок</button>
        </>}
      </Modal>
    </>}
    {section === 'tasks' && sources && <Tasks key={location.search} projectId={project.id} sources={sources} onSource={openSource} />}
    {section === 'questions' && sources && <Questions key={location.search} projectId={project.id} sources={sources} onSource={openSource} />}
    {section === 'claims' && sources && <Claims projectId={project.id} sources={sources} onSource={openSource} />}
    {section === 'settings' && <Team projectId={project.id} />}
    {section === 'settings' && project.demo_package && <DemoResetPanel project={project} onReset={resetComplete} />}
    {section === 'runs' && <RunJournal projectId={project.id} />}
    {section !== 'decisions' && !problem && !sources && <div className="loading" role="status"><LoaderCircle className="spin" size={20} />Загружаем источники…</div>}
    {showingSources && sources && sources.length === 0 && !sourceId && <section className="first-upload"><div className="section-intro"><span className="tile-icon"><ScanText size={21} /></span><div><h2>Добавьте первый источник</h2><p>Например, текст встречи, протокол или рабочую заметку.</p></div></div><UploadForm projectId={project.id} onUploaded={uploaded} /></section>}
    {showingSources && sources && (sources.length > 0 || sourceId) && <div className="workspace-grid">
      <section className="source-library" aria-label="Источники">
        <div className="library-title"><h2>Источники</h2><span>{sources.length}</span></div>
        {sources.map((item) => <button key={item.id} className={`source-row ${item.id === sourceId ? 'selected' : ''}`} onClick={() => openSource(item.id)} aria-current={item.id === sourceId ? 'page' : undefined}>
          <FileText size={20} /><span className="source-label"><strong title={item.name}>{item.name}</strong><span>{SOURCE_KINDS[item.kind]} · {dateLabel(item.meeting_date ?? item.created_at)}</span></span><Chip status={item.status} />
        </button>)}
      </section>
      {sourceId ? <SourcePanel key={sourceId} projectId={project.id} sourceId={sourceId} onDeleted={sourceDeleted} /> : <div className="panel panel-empty"><span className="tile-icon"><ClipboardList size={23} /></span><h2>Выберите источник</h2><p>Откройте его, чтобы посмотреть выводы и цитаты.</p></div>}
    </div>}
    <Modal open={uploading} onOpen={setUploading} title="Добавить источник" description={`Проект «${project.title}»`}>
      {uploading && <UploadForm projectId={project.id} onUploaded={uploaded} />}
    </Modal>
  </div>;
}

const RUN_STEPS: Record<string, string> = {
  source: 'Анализ источника', history: 'История решений', repeats: 'Повторы', tasks: 'Сбор и сверка поручений',
  source_delete: 'Источник удалён',
  claims: 'Проверка расшифровки', claim_board: 'Проверка утверждений', task_schedule: 'Плановая проверка сроков',
  questions: 'Сбор открытых вопросов',
  minutes_generate: 'Черновик протокола', minutes_check: 'Сверка протокола',
};

function RunJournal({ projectId }: { projectId: string }) {
  const [runs, setRuns] = useState<ProjectRun[] | null>(null);
  const [problem, setProblem] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const data = await getProjectRuns(projectId, controller.signal);
        if (!controller.signal.aborted) { setRuns(data); setProblem(''); }
      } catch (error) {
        if (!controller.signal.aborted) setProblem(formatError(error));
      }
      if (!controller.signal.aborted) timer = setTimeout(read, 5000);
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId]);
  return <section className="meeting-review" aria-labelledby="run-heading">
    <div className="section-intro"><span className="tile-icon"><ListRestart size={22} /></span><div><h2 id="run-heading">Журнал запусков</h2></div></div>
    {problem && <Alert>{problem}</Alert>}
    {!runs && !problem && <p role="status">Загружаем запуски…</p>}
    {runs?.length === 0 && <p className="panel decision-empty">В проекте ещё не было запусков.</p>}
    {!!runs?.length && <ul className="panel team-list">{runs.map((run) => <li key={run.id}>
      <div><strong>{RUN_STEPS[run.step] ?? 'Обработка проекта'}</strong>
        {run.source_name && <p>{run.source_name}{Boolean(run.invalidated_reviews) && ` · Сверок снято: ${run.invalidated_reviews}`}</p>}
        <p>{new Date(run.finished_at ?? run.created_at).toLocaleString('ru-RU', { dateStyle: 'medium', timeStyle: 'short' })}
          {run.attempts > 1 && ` · Попыток: ${run.attempts}`}{run.overdue_count !== null && ` · Просрочено: ${run.overdue_count}`}</p></div>
      <Chip status={run.status} />
    </li>)}</ul>}
  </section>;
}

function initialEvidence() {
  const match = /^#L(\d+)(?:-L(\d+))?$/.exec(window.location.hash);
  if (!match) return null;
  return { line_from: Number(match[1]), line_to: Number(match[2] ?? match[1]) };
}

function SourcePanel({ projectId, sourceId, onDeleted }: {
  projectId: string; sourceId: string; onDeleted: (name: string, result: SourceDeletion) => void;
}) {
  const [source, setSource] = useState<SourceDetail | null>(null);
  const [problem, setProblem] = useState('');
  const [retry, setRetry] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteProblem, setDeleteProblem] = useState('');
  const [evidence, setEvidence] = useState(initialEvidence);
  const [mode, setMode] = useState<'result' | 'source'>(() => initialEvidence() ? 'source' : 'result');
  const activeLine = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await getSource(projectId, sourceId, controller.signal);
        if (controller.signal.aborted) return;
        setSource(data);
        setProblem('');
        if (data.status === 'queued' || data.status === 'running' || data.boards_pending) timer = setTimeout(load, 1400);
      } catch (error) { if (!controller.signal.aborted) setProblem(formatError(error)); }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, sourceId, retry]);

  useEffect(() => {
    const syncEvidence = () => { const range = initialEvidence(); setEvidence(range); setMode(range ? 'source' : 'result'); };
    window.addEventListener('hashchange', syncEvidence);
    return () => window.removeEventListener('hashchange', syncEvidence);
  }, []);

  useEffect(() => {
    if (source && mode === 'source' && evidence) activeLine.current?.scrollIntoView({ block: 'nearest' });
  }, [source, mode, evidence]);

  function showResult() {
    setEvidence(null);
    setMode('result');
    if (window.location.hash) window.history.replaceState(null, '', window.location.pathname);
  }

  async function remove() {
    if (!source || deleting) return;
    setDeleting(true);
    setDeleteProblem('');
    try { onDeleted(source.name, await deleteSource(projectId, sourceId)); }
    catch (error) { setDeleteProblem(formatError(error)); setDeleting(false); }
  }

  if (problem) return <div className="panel"><Alert>{problem} <button className="text-button" onClick={() => setRetry((stamp) => stamp + 1)}>Повторить</button></Alert></div>;
  if (!source) return <div className="panel loading" role="status"><LoaderCircle className="spin" size={20} />Открываем источник…</div>;
  const isPending = source.status === 'queued' || source.status === 'running';
  const extracted = ['.docx', '.pptx', '.xls'].includes(sourceExtension(source.name));
  const foundKinds = new Set(source.result?.findings.map((item) => item.kind));
  const marks = [...(source.task_marks ?? []).map((mark) => ({ ...mark, section: 'tasks', type: 'task', label: 'Поручение' })),
    ...(source.claim_marks ?? []).map((mark) => ({ ...mark, section: 'claims', type: 'claim', label: 'Утверждение' })),
    ...(source.question_marks ?? []).map((mark) => ({ ...mark, section: 'questions', type: 'question', label: 'Открытый вопрос' }))];
  return <section className="panel" aria-label="Источник и анализ">
    <div className="panel-header source-panel-header">
      <div className="panel-heading"><span className="tile-icon"><FileText size={20} /></span><div><h2>{source.name}</h2><p>Загружен {dateLabel(source.created_at)}</p></div></div>
      <div className="source-actions"><Chip status={source.status} />
        <button className="button secondary" onClick={() => { setDeleteProblem(''); setConfirming(true); }}><Trash2 size={16} aria-hidden="true" />Удалить источник</button>
      </div>
    </div>
    <Modal open={confirming} onOpen={(open) => { if (!deleting) setConfirming(open); }} title={`Удалить «${source.name}»?`}
      description="Документ и его цитаты станут недоступны. Затронутые результаты обновятся по оставшимся источникам.">
      {deleteProblem && <Alert>{deleteProblem}</Alert>}
      <div className="source-delete-actions">
        <button className="button secondary" disabled={deleting} onClick={() => setConfirming(false)}>Отмена</button>
        <button className="button danger" disabled={deleting} onClick={() => void remove()}>
          {deleting ? <><LoaderCircle size={16} className="spin" />Удаляем…</> : 'Удалить и обновить'}
        </button>
      </div>
    </Modal>
    {source.boards_pending && <div className="decision-notice" role="status">Обновляем списки проекта по этому источнику…</div>}
    <div className="view-switch" aria-label="Раздел источника">
      <button className={mode === 'result' ? 'active' : ''} aria-pressed={mode === 'result'} onClick={showResult}><Sparkles size={16} />Выводы</button>
      <button className={mode === 'source' ? 'active' : ''} aria-pressed={mode === 'source'} onClick={() => setMode('source')}><FileText size={16} />{extracted ? 'Извлечённый текст' : 'Исходный текст'}</button>
    </div>
    {mode === 'source' ? <div className="source-reader">
      {evidence && <div className="reader-heading"><button className="text-button" onClick={showResult}><ArrowLeft size={16} />К выводам</button><span>{evidence.line_from === evidence.line_to ? `Строка ${evidence.line_from}` : `Строки ${evidence.line_from}–${evidence.line_to}`}</span></div>}
      <div className="source-lines" tabIndex={0} aria-label="Текст источника">{source.content.split('\n').map((line, index) => {
        const number = index + 1;
        const highlighted = evidence && number >= evidence.line_from && number <= evidence.line_to;
        const marked = marks.some((mark) => number >= mark.line_from && number <= mark.line_to);
        const starts = marks.filter((mark) => mark.line_from === number);
        return <div key={number} id={`L${number}`} ref={number === evidence?.line_from ? activeLine : undefined}
          className={[highlighted ? 'highlighted' : '', marked ? 'task-marked' : ''].filter(Boolean).join(' ')}>
          <span aria-hidden="true">{number}</span>
          <div className="source-line-text">
            <p>{line || '\u00a0'}</p>
            {starts.length > 0 && <div className="source-task-marks">{starts.map((mark) =>
              <a key={`${mark.type}-${mark.action_id}-${mark.line_to}`} className="source-task-mark" aria-label={`${mark.label}: ${mark.title}`}
                href={`/projects/${projectId}/${mark.section}#${mark.type}-${mark.action_id}`}>{mark.label} <ArrowUpRight size={12} /></a>
            )}</div>}
          </div>
        </div>;
      })}</div>
    </div> : <div className="analysis" aria-live="polite">
      {isPending && <div className="analysis-message" role="status"><LoaderCircle className="spin" size={25} /><div><h3>{source.status === 'queued' ? 'Источник в очереди' : 'Агент проверяет источник'}</h3><p>Статус обновится автоматически. Можно перейти в другой проект и вернуться позже.</p></div></div>}
      {source.status === 'failed' && <Alert>{source.failure === 'rate_limit' ? 'DeepSeek временно ограничил запросы.'
        : source.failure === 'invalid_output' ? 'Не удалось подтвердить выводы DeepSeek.' : 'Анализ не завершился.'} Исходный текст сохранён.</Alert>}
      {source.status === 'complete' && <><div className="result-heading"><h3>Выводы по документу</h3><span><Check size={14} />{source.model ? 'Анализ DeepSeek' : 'Анализ завершён'}</span></div>
        {source.result?.partial && <div className="decision-notice">Частичный результат. Показаны выводы с проверенными цитатами.</div>}
        {(foundKinds.has('action') || foundKinds.has('question') || foundKinds.has('decision')) && <nav className="source-result-links" aria-label="К результатам проекта">
          {foundKinds.has('action') && <a className="text-button" href={`/projects/${projectId}/tasks?source=${sourceId}`}>Поручения из источника</a>}
          {foundKinds.has('question') && <a className="text-button" href={`/projects/${projectId}/questions?source=${sourceId}`}>Вопросы из источника</a>}
          {foundKinds.has('decision') && <a className="text-button" href={`/projects/${projectId}/decisions`}>Решения проекта</a>}
        </nav>}
        {source.result?.findings.length ? <div className="findings">{source.result.findings.map((item, index) => <article className="finding" key={`${item.line_from}-${index}`}>
          <span className={`finding-kind ${item.kind}`}>{KIND_TEXT[item.kind]}</span><h4>{item.text}</h4>
          <blockquote>{item.quote}</blockquote>
          <a className="text-button evidence-link" href={`#L${item.line_from}-L${item.line_to}`} onClick={(event) => {
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            setEvidence(item); setMode('source');
          }}>Открыть источник · {item.line_from === item.line_to ? `строка ${item.line_from}` : `строки ${item.line_from}–${item.line_to}`}<ArrowUpRight size={15} /></a>
        </article>)}</div> : <p className="analysis-empty">В источнике не найдено выводов, которые можно подтвердить цитатами.</p>}
      </>}
    </div>}
  </section>;
}
