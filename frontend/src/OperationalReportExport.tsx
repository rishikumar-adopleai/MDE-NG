import { Download } from 'lucide-react';
import { useState } from 'react';
import { useWorkspace } from './context/WorkspaceContext';
import { downloadOperationalReport } from './data/repositories/workspaceApi';

export function OperationalReportExport() {
  const { identity, runtime } = useWorkspace();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const today = new Date().toISOString().slice(0, 10);
  const month = today.slice(0, 7);
  if (runtime?.mode !== 'dev' || identity?.role !== 'staff' || !identity.permissions.includes('privacy:export')) return null;
  const options = [
    { key: 'daily-nightly-status', query: `format=csv&date=${today}`, label: 'Daily Nightly Status', permission: 'case:read' },
    { key: 'monthly-reconciliation', query: `format=csv&month=${month}`, label: 'Monthly Reconciliation', permission: 'delivery:reconcile' },
    { key: 'monthly-status-travel', query: `format=csv&month=${month}`, label: 'Monthly Status & Travel', permission: 'appointment:read' },
    { key: 'examiner-status', query: `format=csv&date=${today}`, label: 'Examiner Status', permission: 'appointment:read' },
    { key: 'turnaround', query: '', label: 'Turnaround Details', permission: 'delivery:prepare' },
  ].filter(option => identity.permissions.includes(option.permission));
  if (!options.length) return null;

  async function download(key: string, query: string) {
    setPending(true);
    setError('');
    try {
      const file = await downloadOperationalReport(`${key}?${query || 'download=true'}`);
      const url = URL.createObjectURL(file);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${key}-${today}.${query ? 'csv' : 'json'}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not download the report.');
    } finally {
      setPending(false);
    }
  }

  return (
    <details className="dashboard-export-menu">
      <summary title="Export data" aria-label="Export data">
        <Download size={15} aria-hidden="true" />
        <span>Export data</span>
      </summary>
      <div className="dashboard-export-options" aria-label="Choose an operational report">
        {options.map(option => <button type="button" key={option.key} disabled={pending}
          onClick={() => void download(option.key, option.query)}>
          {option.label} · {option.query ? 'CSV' : 'JSON'}
        </button>)}
        {error && <p role="alert">{error}</p>}
      </div>
    </details>
  );
}
