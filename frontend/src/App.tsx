import { HeadingText } from './HeadingText';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertCircle, CheckCircle2, X, Hospital } from 'lucide-react';
import { WorkspaceProvider, useWorkspace } from './context/WorkspaceContext';
import { getWorkItemsByStage, searchESRs } from './domain/selectors';
import { AccountAccess } from './context/DemoSignIn';
import { loadAdminWorkspaceOverview, logout, switchWorkspace, type WorkspaceIdentity, type WorkspacePayload, type WorkspaceRole } from './data/repositories/workspaceApi';
import type { IntakeStatus } from './domain/model';
import { ReadOnlyStageQueue } from './stages/ReadOnlyStageQueue';
import { IntakePage } from './stages/IntakePage';
import { TriagePage } from './stages/TriagePage';
import { SchedulingPage } from './stages/SchedulingPage';
import { ClinicalPage } from './stages/ClinicalPage';
import { QAPage } from './stages/QAPage';
import { DeliveryPage } from './stages/DeliveryPage';
import { SourceStageRecords } from './stages/SourceStageRecords';
import { navItems, type StageKey } from './stages/model';
import { dateLabel, formatActivityLabel, formatWorkspaceCopy, toCaseItem } from './stages/presentation';
import { WorkspaceNavigation, WorkspaceTopbar } from './WorkspaceNavigation';
import { readWorkspaceLocation, workspaceHref, type WorkspacePage } from './workspaceRoutes';
import { DashboardPage } from './DashboardPage';

function WorkspaceApp() {
  const { state, loading, storageError, runtime, sessionExpired, identity } = useWorkspace();
  if (loading) return <div className="app-backdrop"><div className="workspace-loading"><Hospital size={24} /><b>Loading examination workspace</b></div></div>;
  if (identity && identity.role !== 'staff') return <ScopedAccountPortal identity={identity} state={state} />;
  if (!state && runtime?.mode === 'dev' && runtime.authRequired && !storageError) return <AccountAccess runtime={runtime} sessionExpired={sessionExpired} />;
  if (!state) return <div className="app-backdrop"><div className="workspace-loading" role="alert"><AlertCircle size={24} /><b>Workspace unavailable</b><span>{storageError || 'Production sign-in requires a configured identity provider.'}</span><button className="btn btn-outline" onClick={() => window.location.reload()}>Retry</button></div></div>;
  return <WorkspaceShell state={state} />;
}

const workspaceRoleLabels: Record<WorkspaceRole, string> = {
  admin: 'Admin', staff: 'Staff', va: 'VA', claimant: 'Claimant',
};

function WorkspaceRolePicker({ identity }: { identity?: WorkspaceIdentity }) {
  if (!identity?.workspaceModes?.length) return null;
  const available: WorkspaceRole[] = ['admin', ...identity.workspaceModes];
  return <label>
    Workspace{' '}
    <select value={identity.role} onChange={event => switchWorkspace(event.target.value as WorkspaceRole)}>
      {available.map(role => <option key={role} value={role}>{workspaceRoleLabels[role]}</option>)}
    </select>
  </label>;
}

function ScopedAccountPortal({ identity, state }: { identity: WorkspaceIdentity; state?: WorkspacePayload }) {
  const [error, setError] = useState('');
  const [overview, setOverview] = useState<Awaited<ReturnType<typeof loadAdminWorkspaceOverview>>>();
  const canViewOverview = identity.role === 'admin' && identity.permissions.includes('workspace:overview');
  useEffect(() => {
    if (!canViewOverview) return;
    const controller = new AbortController();
    void loadAdminWorkspaceOverview(controller.signal).then(result => {
      if (!controller.signal.aborted) setOverview(result);
    }).catch(() => {
      if (!controller.signal.aborted) setError('The workspace overview could not be loaded.');
    });
    return () => controller.abort();
  }, [canViewOverview, identity.id]);
  const records = identity.role === 'va' ? state?.vaView?.examinations ?? [] : state?.claimantView?.examinations ?? [];
  const title = canViewOverview ? 'Workspace overview' : identity.role === 'va' ? 'Government examination oversight' : identity.role === 'claimant' ? 'Your examination information' : 'Account administration';
  const description = identity.role === 'admin'
    ? canViewOverview ? 'Development case totals and open work by stage.' : 'This account manages users and access assignments.'
    : identity.role === 'va'
      ? 'Only examinations within your approved organization scope are shown.'
      : 'Only information linked to your verified account is shown.';
  async function signOut() {
    try { await logout(); window.location.reload(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : 'Could not sign out.'); }
  }
  return <main className="account-page"><section className="account-card" aria-labelledby="scoped-title">
    <div className="account-brand"><span><Hospital size={21} aria-hidden="true" /></span>MDE-NG</div>
    <h1 id="scoped-title">{title}</h1>
    <WorkspaceRolePicker identity={identity} />
    <p>{description}</p>
    {canViewOverview ? overview ? <>
      <p><strong>{overview.caseCount}</strong> development cases</p>
      <dl aria-label="Open work by stage">{Object.entries(overview.stageCounts).map(([stage, count]) =>
        <div key={stage}><dt>{stage}</dt><dd>{count}</dd></div>
      )}</dl>
    </> : !error && <p role="status">Loading workspace overview…</p> :
      identity.role === 'admin' ? <p className="account-hint">Use the secured account and assignment administration endpoints for authorized changes.</p> :
      records.length ? <ul aria-label="Authorized examinations">{records.map((record) => <li key={record.id}>
        <b>{('reference' in record && record.reference) || record.id}</b><span>{record.status || 'Status unavailable'}</span>
        {'appointments' in record && record.appointments.map((appointment) => <small key={appointment.id}>{appointment.startsAt || 'Appointment time unavailable'} · {appointment.status}</small>)}
      </li>)}</ul> : <p>No examination information is currently available to this account.</p>}
    {error && <p role="alert">{error}</p>}
    <button className="account-submit" onClick={() => void signOut()}>Sign out</button>
  </section></main>;
}

const stagePermission: Record<StageKey, string> = {
  Intake: 'intake:receive',
  'Medical Triage': 'triage:prepare',
  Scheduling: 'appointment:read',
  'Clinical Evaluation': 'clinical:read',
  'Internal QA': 'qa:review',
  'VA Delivery & Review': 'delivery:prepare',
};

function WorkspaceShell({ state }: { state: WorkspacePayload }) {
  const { storageError, runtime, identity } = useWorkspace();
  const availableStages = new Set(navItems.map(({ name }) => name)
    .filter(name => identity?.permissions.includes(stagePermission[name])));
  const initialLocation = readWorkspaceLocation(window.location);
  const [page, setPage] = useState<WorkspacePage>(initialLocation.page);
  const [stage, setStage] = useState<StageKey>(() => initialLocation.page === 'Dashboard' ? 'Intake' : initialLocation.page);
  const [selectedId, setSelectedId] = useState(initialLocation.esrId ?? '');
  const [selectedEntityId, setSelectedEntityId] = useState<string>();
  const [intakeStatus, setIntakeStatus] = useState<IntakeStatus | 'all'>('all');
  const [stageView, setStageView] = useState<'queue' | 'source'>();
  const [query, setQuery] = useState('');
  const [queueFilter, setQueueFilter] = useState<'all' | 'exception' | 'review' | 'ready'>('all');
  const [mobileNav, setMobileNav] = useState(false);
  const [toast, setToast] = useState<{ message: string; esrId?: string; stage: StageKey }>();
  const toastTimer = useRef<number | undefined>(undefined);
  const [activityOpen, setActivityOpen] = useState(false);
  const activityCloseRef = useRef<HTMLButtonElement>(null);
  const pageScrollRef = useRef<HTMLDivElement>(null);
  const focusStageHeading = useRef(false);

  const resetPage = useCallback((target: WorkspacePage, esrId?: string) => {
    focusStageHeading.current = true;
    setPage(target);
    setStage(target === 'Dashboard' ? 'Intake' : target);
    setSelectedId(esrId ?? '');
    setStageView(undefined);
    setSelectedEntityId(undefined);
    setQueueFilter('all');
    setQuery('');
    setActivityOpen(false);
    setMobileNav(false);
  }, []);

  useEffect(() => {
    const onPopState = () => {
      const route = readWorkspaceLocation(window.location);
      resetPage(route.page, route.esrId);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [resetPage]);

  useEffect(() => {
    const scroll = pageScrollRef.current;
    if (scroll) scroll.scrollTop = 0;
    if (!scroll || !focusStageHeading.current) return;
    const frame = requestAnimationFrame(() => {
      focusStageHeading.current = false;
      scroll.querySelector('h1')?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [stage]);
  useEffect(() => {
    if (!activityOpen || stage !== 'Intake') return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    activityCloseRef.current?.focus();
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setActivityOpen(false);
      if (event.key === 'Tab') {
        event.preventDefault();
        activityCloseRef.current?.focus();
      }
    };
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('keydown', handleKey);
      opener?.focus();
    };
  }, [activityOpen, stage]);

  const navigateTo = (target: WorkspacePage, esrId?: string) => {
    if (target !== 'Dashboard' && !availableStages.has(target)) return;
    if (page === target && (esrId ?? '') === selectedId) {
      setMobileNav(false);
      return;
    }
    window.history.pushState(null, '', workspaceHref(target, esrId));
    resetPage(target, esrId);
  };
  const selectESR = (id: string) => navigateTo(page === 'Dashboard' ? 'Intake' : page, id || undefined);

  const stageItems = getWorkItemsByStage(state, stage);
  const showSource = runtime?.simulationEnabled && stage !== 'Intake' && stageView === 'source';
  const stageIds = new Set(stageItems.map(item => item.esrId));
  const matches = searchESRs(state, query).filter(item => stageIds.has(item.id) &&
    (stage !== 'Intake' || intakeStatus === 'all' || item.intakeStatus === intakeStatus));
  const matchedIds = new Set(matches.map(item => item.id));
  const intakeViews = stage === 'Intake' ? state.intake?.viewsByEsrId : undefined;
  const hasException = (item: typeof stageItems[number]) => item.status === 'blocked' || item.blockingReasons.length > 0 ||
    Boolean(intakeViews?.[item.esrId]?.needsReadableEvidence);
  const stageExceptionCount = stage === 'Medical Triage' && state.triage
    ? new Set(state.triage.rows.filter(row => row.awaitingResponse || !row.readableEvidence).map(row => row.esrId)).size
    : new Set(stageItems.filter(hasException).map(item => item.esrId)).size;
  const exceptionIds = new Set(stageItems.filter(item => matchedIds.has(item.esrId) && hasException(item)).map(item => item.esrId));
  const reviewIds = new Set(stageItems.filter(item => matchedIds.has(item.esrId) &&
    (item.status === 'in-progress' || ['Medical Triage', 'Clinical Evaluation', 'Internal QA'].includes(stage)))
    .map(item => item.esrId));
  const readyIds = new Set(stageItems.filter(item => matchedIds.has(item.esrId) &&
    (intakeViews ? intakeViews[item.esrId]?.canValidate : item.status === 'queued' && !exceptionIds.has(item.esrId)))
    .map(item => item.esrId));
  const queueItems = [
    { label: 'All cases', key: 'all' as const, ids: matchedIds },
    { label: 'Exceptions', key: 'exception' as const, ids: exceptionIds },
    { label: 'Review', key: 'review' as const, ids: reviewIds },
    { label: 'Ready', key: 'ready' as const, ids: readyIds },
  ];
  const visibleIds = (queueItems.find(item => item.key === queueFilter) ?? queueItems[0]).ids;
  const actualSelectedId = visibleIds.has(selectedId) ? selectedId
    : intakeViews ? state.intake?.queueIds.find(id => visibleIds.has(id))
      : matches.find(item => visibleIds.has(item.id))?.id;
  const notify = (message: string) => {
    window.clearTimeout(toastTimer.current);
    setToast({ message, esrId: actualSelectedId, stage });
    toastTimer.current = window.setTimeout(() => setToast(undefined), 3600);
  };
  const selectedESR = actualSelectedId ? state.esrsById[actualSelectedId] : undefined;
  const nextStage: Partial<Record<StageKey, StageKey>> = { Intake: 'Medical Triage', 'Medical Triage': 'Scheduling', Scheduling: 'Clinical Evaluation', 'Clinical Evaluation': 'Internal QA', 'Internal QA': 'VA Delivery & Review' };
  const onContinue = (esrId: string) => {
    const next = nextStage[stage];
    if (next) navigateTo(next, esrId);
  };
  const openSource = () => setStageView('source');
  const stageProps = {selectedEntityId, openSource, filters: queueItems.map(({key, label}) => ({key, label})),
    activeFilter: queueFilter, onFilterChange: setQueueFilter, query, onQueryChange: setQuery, visibleIds: matchedIds, selectedId, onSelect: selectESR,
    onReset: () => { setQuery(''); setQueueFilter('all'); },
    onNavigate: (target: StageKey, id: string, entityId?: string) => { navigateTo(target, id); setSelectedEntityId(entityId); },
  };
  const activities = selectedESR ? Object.values(state.activitiesById).filter((item) => item.esrId === selectedESR.id).sort((a, b) => b.at.localeCompare(a.at)).slice(0, 100) : [];

  return <div className="app-backdrop"><div className="app-shell workflow-shell" data-stage={stage}>
    <a className="workflow-skip-link" href="#workspace-content">Skip to content</a>
    <WorkspaceNavigation page={page} onNavigate={navigateTo} availableStages={availableStages} open={mobileNav} onClose={() => setMobileNav(false)} />
    <main className="main-area" id="workspace-content" tabIndex={-1}>
      <WorkspaceTopbar openNavigation={() => setMobileNav(true)} navigationOpen={mobileNav}
        canSignOut={runtime?.mode === 'dev'} exceptions={page === 'Dashboard' ? 0 : stageExceptionCount} exceptionsSelected={queueFilter === 'exception'} showExceptions={false}
        onExceptions={() => {
          setStageView('queue');
          setQuery('');
          setIntakeStatus('all');
          setQueueFilter(queueFilter === 'exception' ? 'all' : 'exception');
        }}>
        <WorkspaceRolePicker identity={identity} />
      </WorkspaceTopbar>
      {storageError && <div className="storage-warning" role="alert"><AlertCircle size={16} /><span><b>Workspace is read-only</b> The service returned an error: {storageError} Changes cannot be saved.</span></div>}
      <div className="page-scroll" ref={pageScrollRef}><div className="page-main">
        {page === 'Dashboard' && <DashboardPage state={state} onOpen={(target, id) => navigateTo(target, id || undefined)} />}
        {page !== 'Dashboard' && runtime?.simulationEnabled === false && <ReadOnlyStageQueue key={stage} stage={stage} state={state}
          rows={matches.filter(item => visibleIds.has(item.id)).map(item => toCaseItem(state, item))} selectedId={actualSelectedId} onSelect={selectESR}
          filters={queueItems.map(({key, label, ids}) => ({key, label, count: ids.size}))} activeFilter={queueFilter} onFilterChange={setQueueFilter}
          query={query} onQueryChange={setQuery} onReset={stageProps.onReset} onHistory={() => setActivityOpen(true)} />}
        {page !== 'Dashboard' && runtime?.simulationEnabled && stage === 'Intake' && <IntakePage onReceived={id => { setQuery(''); setQueueFilter('all'); setIntakeStatus('all'); selectESR(id); }} intakeStatus={intakeStatus} onIntakeStatus={setIntakeStatus} query={query} onQueryChange={setQuery} filters={queueItems.map(({ key, label, ids }) => ({ key, label, count: ids.size }))} activeFilter={queueFilter} onFilterChange={setQueueFilter} onHistory={() => setActivityOpen(true)} visibleIds={visibleIds} selectedId={actualSelectedId ?? ''} onSelect={selectESR} notify={notify} onContinue={onContinue} />}
        {showSource && <SourceStageRecords key={stage} stage={stage} openQueue={() => setStageView('queue')} />}
        {runtime?.simulationEnabled && !showSource && stage === 'Medical Triage' && <TriagePage openSource={openSource} query={query} onQueryChange={setQuery} filters={queueItems.map(({ key, label }) => ({ key, label: key === 'all' ? 'All contentions' : label }))} activeFilter={queueFilter} onFilterChange={setQueueFilter} selectedId={selectedId} onSelect={selectESR} onScheduling={(id, entityId) => stageProps.onNavigate('Scheduling', id, entityId)} />}
        {runtime?.simulationEnabled && !showSource && stage === 'Scheduling' && <SchedulingPage {...stageProps} />}
        {runtime?.simulationEnabled && !showSource && stage === 'Clinical Evaluation' && <ClinicalPage {...stageProps} />}
        {runtime?.simulationEnabled && !showSource && stage === 'Internal QA' && <QAPage {...stageProps} />}
        {runtime?.simulationEnabled && !showSource && stage === 'VA Delivery & Review' && <DeliveryPage {...stageProps} />}
      </div></div></main>
  </div>{toast && <div className="toast workflow-toast" role="status"><span className="toast-icon"><CheckCircle2 size={18} /></span><span className="toast-copy"><small><HeadingText>{toast.message.toLowerCase().includes('could not') || toast.message.toLowerCase().includes('required') ? 'Action needs attention' : 'Action recorded'}</HeadingText></small><b>{toast.message}</b><em>{toast.esrId} · {toast.stage}</em></span><button type="button" aria-label="Dismiss notification" onClick={() => setToast(undefined)}><X size={15} /></button></div>}
    {activityOpen && selectedESR && <div className="activity-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setActivityOpen(false); }}><section className="activity-dialog" role="dialog" aria-modal="true" aria-labelledby="activity-title"><header><div><small><HeadingText>Workspace history</HeadingText></small><h2 id="activity-title">{selectedESR.id} Activity</h2></div><button type="button" className="icon-button" aria-label="Close activity history" ref={activityCloseRef} onClick={() => setActivityOpen(false)}><X size={18} /></button></header><p>These records summarize workspace activity. They are not an immutable audit record or proof of VA activity.</p><div className="activity-list">{activities.map((event) => <article key={event.id}><span><b>{formatActivityLabel(event.action)}</b><small>{event.entityType} · {event.entityId}</small></span><time dateTime={event.at}>{dateLabel(event.at)}</time>{event.rationale && <p>{formatWorkspaceCopy(event.rationale)}</p>}</article>)}{activities.length === 0 && <div className="empty-state">No workflow events have been recorded for this ESR.</div>}</div></section></div>}
  </div>;
}

export default function App() {
  return <WorkspaceProvider><WorkspaceApp /></WorkspaceProvider>;
}
