import React, { useCallback, useEffect, useState } from 'react'
import { BookOpen, Download, FileText, ListTodo, Pencil, Save, Trash2, X } from 'lucide-react'
import { useApp } from '../context/store.jsx'

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'

function downloadText(filename, content) {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

function noteDate(note) {
  const value = new Date(note.created_at)
  return Number.isNaN(value.getTime()) ? 'Saved voice note' : value.toLocaleString()
}

export default function VoiceNotes() {
  const { authFetch, addTask, showToast } = useApp()
  const [notes, setNotes] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [busy, setBusy] = useState({})
  const [taskSuggestions, setTaskSuggestions] = useState({})
  const [reviewers, setReviewers] = useState({})
  const [editingNotes, setEditingNotes] = useState({})
  const [transcriptDrafts, setTranscriptDrafts] = useState({})

  const loadNotes = useCallback(async () => {
    setLoading(true)
    setLoadError('')
    try {
      const response = await authFetch(`${API_BASE}/voice-notes`)
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not load voice notes.')
      setNotes(payload.notes || [])
    } catch (error) {
      setLoadError(error.message || 'Could not load voice notes.')
    } finally {
      setLoading(false)
    }
  }, [authFetch])

  useEffect(() => {
    loadNotes()
  }, [loadNotes])

  async function generateTasks(note) {
    setBusy((current) => ({ ...current, [note.id]: 'tasks' }))
    try {
      const response = await authFetch(`${API_BASE}/voice-notes/${note.id}/tasks`, { method: 'POST' })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not extract tasks.')
      setTaskSuggestions((current) => ({ ...current, [note.id]: payload.tasks || [] }))
    } catch (error) {
      showToast(error.message || 'Could not extract tasks.')
    } finally {
      setBusy((current) => ({ ...current, [note.id]: '' }))
    }
  }

  async function generateReviewer(note) {
    setBusy((current) => ({ ...current, [note.id]: 'reviewer' }))
    try {
      const response = await authFetch(`${API_BASE}/voice-notes/${note.id}/reviewer`, { method: 'POST' })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not generate a reviewer.')
      setReviewers((current) => ({ ...current, [note.id]: payload.reviewer }))
    } catch (error) {
      showToast(error.message || 'Could not generate a reviewer.')
    } finally {
      setBusy((current) => ({ ...current, [note.id]: '' }))
    }
  }

  async function createTask(note, suggestion, index) {
    const saved = await addTask({
      title: suggestion.title,
      subject: suggestion.subject,
      priority: suggestion.priority,
      due: suggestion.due_date,
      status: 'To do'
    })
    if (!saved) return
    setTaskSuggestions((current) => ({
      ...current,
      [note.id]: current[note.id].filter((_, taskIndex) => taskIndex !== index)
    }))
  }

  async function deleteNote(note) {
    if (!window.confirm('Delete this saved voice note?')) return
    setBusy((current) => ({ ...current, [note.id]: 'delete' }))
    try {
      const response = await authFetch(`${API_BASE}/voice-notes/${note.id}`, { method: 'DELETE' })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not delete the voice note.')
      setNotes((current) => current.filter((item) => item.id !== note.id))
      showToast('Voice note deleted.')
    } catch (error) {
      showToast(error.message || 'Could not delete the voice note.')
    } finally {
      setBusy((current) => ({ ...current, [note.id]: '' }))
    }
  }

  function startEditingNote(note) {
    setTranscriptDrafts((current) => ({ ...current, [note.id]: note.transcript }))
    setEditingNotes((current) => ({ ...current, [note.id]: true }))
  }

  function cancelEditingNote(note) {
    setEditingNotes((current) => ({ ...current, [note.id]: false }))
    setTranscriptDrafts((current) => {
      const next = { ...current }
      delete next[note.id]
      return next
    })
  }

  async function saveTranscript(note) {
    const transcript = String(transcriptDrafts[note.id] || '').trim()
    if (!transcript) {
      showToast('A voice note transcript cannot be empty.')
      return
    }

    setBusy((current) => ({ ...current, [note.id]: 'save' }))
    try {
      const response = await authFetch(`${API_BASE}/voice-notes/${note.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transcript })
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not update the voice note.')
      setNotes((current) => current.map((item) => (
        item.id === note.id ? payload.note : item
      )))
      setTaskSuggestions((current) => {
        const next = { ...current }
        delete next[note.id]
        return next
      })
      setReviewers((current) => {
        const next = { ...current }
        delete next[note.id]
        return next
      })
      cancelEditingNote(note)
      showToast('Voice note updated.')
    } catch (error) {
      showToast(error.message || 'Could not update the voice note.')
    } finally {
      setBusy((current) => ({ ...current, [note.id]: '' }))
    }
  }

  return (
    <section className="voice-notes-section">
      {loading ? (
        <div className="panel" role="status">Loading voice notes...</div>
      ) : loadError ? (
        <div className="panel" role="alert">
          <p>{loadError}</p>
          <button className="btn btn-secondary" onClick={loadNotes}>Try again</button>
        </div>
      ) : notes.length === 0 ? (
        <div className="panel empty">
          No voice notes yet. In chat, say or type “Save this as a voice note,” then provide what to save. You can also use the ESP32 button.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {notes.map((note) => (
            <article className="panel" key={note.id}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '1rem', flexWrap: 'wrap' }}>
                <div>
                  <h2 style={{ margin: 0, fontSize: '1rem' }}>{noteDate(note)}</h2>
                  <span style={{ color: 'var(--text-muted)', fontSize: '0.8rem' }}>Transcript reference</span>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                  <button
                    className="btn btn-secondary"
                    onClick={() => downloadText(`voice-note-${note.id}.txt`, note.transcript)}
                  >
                    <Download size={15} /> Download transcript
                  </button>
                  <button
                    className="btn btn-ghost"
                    aria-label="Delete voice note"
                    title="Delete voice note"
                    disabled={busy[note.id] === 'delete'}
                    onClick={() => deleteNote(note)}
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              </div>

              <details style={{ marginTop: '0.85rem' }} open>
                <summary style={{ cursor: 'pointer', fontWeight: 600 }}>Transcript</summary>
                {editingNotes[note.id] ? (
                  <div>
                    <textarea
                      aria-label="Edit voice note transcript"
                      value={transcriptDrafts[note.id] || ''}
                      onChange={(event) => setTranscriptDrafts((current) => ({
                        ...current,
                        [note.id]: event.target.value
                      }))}
                      rows={6}
                      style={{ width: '100%', marginTop: '0.75rem', resize: 'vertical' }}
                    />
                    <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.5rem' }}>
                      <button
                        className="btn btn-primary"
                        disabled={Boolean(busy[note.id])}
                        onClick={() => saveTranscript(note)}
                      >
                        <Save size={15} /> Save
                      </button>
                      <button
                        className="btn btn-secondary"
                        disabled={Boolean(busy[note.id])}
                        onClick={() => cancelEditingNote(note)}
                      >
                        <X size={15} /> Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <p style={{ whiteSpace: 'pre-wrap', lineHeight: 1.6 }}>{note.transcript}</p>
                    <button
                      className="btn btn-secondary"
                      disabled={Boolean(busy[note.id])}
                      onClick={() => startEditingNote(note)}
                    >
                      <Pencil size={15} /> Edit transcript
                    </button>
                  </>
                )}
              </details>

              <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap', marginTop: '0.75rem' }}>
                <button
                  className="btn btn-secondary"
                  disabled={Boolean(busy[note.id]) || Boolean(editingNotes[note.id])}
                  onClick={() => generateTasks(note)}
                >
                  <ListTodo size={15} /> {busy[note.id] === 'tasks' ? 'Finding tasks...' : 'Extract tasks'}
                </button>
                <button
                  className="btn btn-secondary"
                  disabled={Boolean(busy[note.id]) || Boolean(editingNotes[note.id])}
                  onClick={() => generateReviewer(note)}
                >
                  <BookOpen size={15} /> {busy[note.id] === 'reviewer' ? 'Making reviewer...' : 'Generate reviewer'}
                </button>
              </div>

              {taskSuggestions[note.id] && (
                <section style={{ marginTop: '1rem' }} aria-label="Suggested tasks">
                  <h3 style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.95rem' }}>
                    <ListTodo size={16} /> Suggested tasks
                  </h3>
                  {taskSuggestions[note.id].length ? taskSuggestions[note.id].map((suggestion, index) => (
                    <div
                      key={`${suggestion.title}-${index}`}
                      style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '1rem', padding: '0.65rem 0', borderTop: '1px solid var(--border-card)' }}
                    >
                      <div>
                        <strong>{suggestion.title}</strong>
                        <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem' }}>
                          {suggestion.subject} · {suggestion.priority}
                          {suggestion.due_date ? ` · Due ${suggestion.due_date}` : ''}
                        </div>
                      </div>
                      <button className="btn btn-primary" onClick={() => createTask(note, suggestion, index)}>
                        Add task
                      </button>
                    </div>
                  )) : <p>No actionable tasks were found in this note.</p>}
                </section>
              )}

              {reviewers[note.id] && (
                <section style={{ marginTop: '1rem' }} aria-label="Generated reviewer">
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap' }}>
                    <h3 style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.95rem' }}>
                      <FileText size={16} /> Study reviewer
                    </h3>
                    <button
                      className="btn btn-secondary"
                      onClick={() => downloadText(`voice-note-reviewer-${note.id}.txt`, reviewers[note.id])}
                    >
                      <Download size={15} /> Download reviewer
                    </button>
                  </div>
                  <pre style={{ whiteSpace: 'pre-wrap', font: 'inherit', lineHeight: 1.6 }}>{reviewers[note.id]}</pre>
                </section>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  )
}
