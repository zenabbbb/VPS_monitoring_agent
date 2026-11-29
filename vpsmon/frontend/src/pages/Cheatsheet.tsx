import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, errorText, type CheatsheetNote } from '../api';
import {
  Badge,
  Collapsible,
  ConfirmDialog,
  ErrorBox,
  Field,
  fmtTime,
  ListEditor,
  Loading,
  Markdown,
  Modal,
  useLoad,
} from '../components/ui';

export default function CheatsheetPage() {
  const { data, error, loading, reload } = useLoad(() => api.cheatsheet(), []);
  const [onlyFlagged, setOnlyFlagged] = useState(false);
  const [service, setService] = useState('');
  const [editing, setEditing] = useState<CheatsheetNote | null>(null);
  const [deleting, setDeleting] = useState<CheatsheetNote | null>(null);

  const services = [...new Set((data ?? []).flatMap((n) => n.services ?? []))].sort();
  const notes = (data ?? []).filter((n) => (!onlyFlagged || n.flagged) && (!service || n.services?.includes(service)));

  return (
    <div className="page">
      <div className="page-head">
        <h1>Cheatsheet</h1>
      </div>
      <p className="muted small">
        Short notes the monitoring agent writes for itself after an investigation, so it is faster next time. You can fix
        or delete them.
      </p>
      <div className="filters">
        <label>
          Service
          <select value={service} onChange={(e) => setService(e.target.value)}>
            <option value="">All</option>
            {services.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="check small">
          <input type="checkbox" checked={onlyFlagged} onChange={(e) => setOnlyFlagged(e.target.checked)} />
          Only flagged
        </label>
        <button className="btn btn-small" onClick={reload} disabled={loading}>
          Refresh
        </button>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && notes.length === 0 && (
        <p className="muted">{data.length ? 'No notes match.' : 'No notes yet. The agent adds them as it investigates.'}</p>
      )}
      <div className="note-list">
        {notes.map((n) => (
          <section key={n.id} className="card">
            <div className="page-head note-head">
              <h2>
                {n.title}{' '}
                {n.flagged && (
                  <Badge tone="bad" title="Someone said this may be wrong">
                    flagged
                  </Badge>
                )}
              </h2>
              <div className="row">
                <button className="btn btn-small" onClick={() => setEditing(n)}>
                  Edit
                </button>
                <button className="btn btn-small btn-danger" onClick={() => setDeleting(n)}>
                  Delete
                </button>
              </div>
            </div>
            <p className="small muted">
              {n.services?.length ? n.services.join(', ') : 'no service'}
              {' · '}
              {n.investigation_id !== null ? (
                <Link to={`/investigations/${n.investigation_id}`}>from investigation #{n.investigation_id}</Link>
              ) : (
                'no investigation'
              )}
              {' · updated '}
              {fmtTime(n.updated_at)}
            </p>
            <Collapsible summary="Show note">
              <Markdown>{n.body}</Markdown>
            </Collapsible>
          </section>
        ))}
      </div>
      {editing && (
        <EditNoteDialog
          note={editing}
          onClose={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null);
            await reload();
          }}
        />
      )}
      {deleting && (
        <ConfirmDialog
          title={`Delete "${deleting.title}"?`}
          message={<p>The agent will no longer see this note.</p>}
          confirmLabel="Delete note"
          danger
          onConfirm={async () => {
            await api.deleteCheatsheetNote(deleting.id);
            setDeleting(null);
            await reload();
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </div>
  );
}

function EditNoteDialog({ note, onClose, onSaved }: { note: CheatsheetNote; onClose: () => void; onSaved: () => void }) {
  const [title, setTitle] = useState(note.title);
  const [body, setBody] = useState(note.body);
  const [services, setServices] = useState<string[]>(note.services ?? []);
  const [preview, setPreview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return setError('Enter a title.');
    setBusy(true);
    setError(null);
    try {
      await api.saveCheatsheetNote(note.id, {
        title: title.trim(),
        body,
        services: services.map((s) => s.trim()).filter(Boolean),
      });
      onSaved();
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  };

  return (
    <Modal title="Edit note" onClose={() => !busy && onClose()} wide>
      <form onSubmit={save}>
        <Field label="Title" htmlFor="note-title">
          <input id="note-title" value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Note (markdown)" htmlFor="note-body">
          {preview ? (
            <div className="card">
              <Markdown>{body}</Markdown>
            </div>
          ) : (
            <textarea id="note-body" className="mono" rows={14} value={body} onChange={(e) => setBody(e.target.value)} />
          )}
        </Field>
        <button type="button" className="btn btn-small" onClick={() => setPreview((p) => !p)}>
          {preview ? 'Edit text' : 'Preview'}
        </button>
        <Field label="Services">
          <ListEditor value={services} onChange={setServices} placeholder="FastAPI backend" addLabel="Add service" mono={false} />
        </Field>
        <ErrorBox error={error} />
        <div className="row-end">
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy}>
            {busy ? 'Saving…' : 'Save'}
          </button>
        </div>
      </form>
    </Modal>
  );
}
