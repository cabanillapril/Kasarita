import React, { useEffect, useState } from 'react'
import { useApp } from '../context/store.jsx'
import { cap } from '../utils.js'

export default function TaskForm({ existing, onDone }) {
  const { addTask, updateTask, subjects } = useApp()
  const isEdit = !!existing
  const [title, setTitle] = useState(existing?.title || '')
  const existingSubjectName = existing?.subject || existing?.category
  const activeSubjects = subjects.filter((item) => !item.archived_at)
  const selectedSubject = subjects.find((item) => item.id === existing?.subject_id)
  const availableSubjects = selectedSubject?.archived_at
    ? [...activeSubjects, selectedSubject]
    : activeSubjects
  const [subjectId, setSubjectId] = useState(existing?.subject_id || '')
  const [priority, setPriority] = useState(existing?.priority || 'Medium')
  const [status, setStatus] = useState(existing?.status || 'To do')
  const [due, setDue] = useState(existing?.due || '')
  const [notes, setNotes] = useState(existing?.notes || '')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (existing?.subject_id && subjects.some((item) => item.id === existing.subject_id)) {
      setSubjectId(existing.subject_id)
      return
    }
    const matching = subjects.find((item) =>
      item.name.toLocaleLowerCase() === String(existingSubjectName || '').toLocaleLowerCase()
    )
    if (matching) setSubjectId(matching.id)
    else if (!subjectId && activeSubjects.length) setSubjectId(activeSubjects[0].id)
  }, [subjects, existing?.subject_id, existingSubjectName, subjectId, activeSubjects])

  async function submit(e) {
    e.preventDefault()
    if (!title.trim() || saving || !subjectId) return
    const subject = subjects.find((item) => item.id === subjectId)
    if (!subject) return
    const fields = {
      title: cap(title.trim()),
      subject_id: subject.id,
      subject: subject.name,
      priority,
      status,
      due: due || null,
      notes: notes.trim()
    }
    setSaving(true)
    try {
      if (isEdit) {
        const saved = await updateTask(existing.id, fields)
        if (!saved) return
      } else {
        const saved = await addTask(fields)
        if (!saved) return
      }
      onDone()
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="authform" onSubmit={submit}>
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} required placeholder="e.g. Finish thesis chapter 2" />
      </label>
      <div className="field-row">
        <div className="field">
          <label>Subject</label>
          <select value={subjectId} onChange={(e) => setSubjectId(e.target.value)} required disabled={!availableSubjects.length}>
            {availableSubjects.map((item) => <option key={item.id} value={item.id}>{item.name}{item.archived_at ? ' (archived)' : ''}</option>)}
          </select>
        </div>
        <div className="field">
          <label>Priority</label>
          <select value={priority} onChange={(e) => setPriority(e.target.value)}>
            <option>High</option>
            <option>Medium</option>
            <option>Low</option>
          </select>
        </div>
      </div>
      <div className="field-row">
        <div className="field">
          <label>Due date</label>
          <input type="date" value={due || ''} onChange={(e) => setDue(e.target.value)} />
        </div>
        <div className="field">
          <label>Status</label>
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option>To do</option>
            <option>In progress</option>
            <option>Done</option>
          </select>
        </div>
      </div>
      <label>
        Notes
        <textarea rows="2" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Optional" />
      </label>
      <div className="modal-actions">
        <button type="button" className="btn btn-ghost"         onClick={onDone}
        disabled={saving}>
          Cancel
        </button>
        <button type="submit" className="btn btn-accent" disabled={saving || !subjectId}>
        {saving ? 'Saving...' : isEdit ? 'Save changes' : 'Add task'}
        </button>
      </div>
    </form>
  )
}
