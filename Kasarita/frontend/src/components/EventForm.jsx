import React, { useState } from 'react'
import { useApp } from '../context/store.jsx'
import { manilaDateTimeParts, todayISO } from '../utils.js'

export default function EventForm({ onDone, existing = null, defaultType = 'Class' }) {
  const { addEvent, updateReminder } = useApp()
  const reminderDateTime = existing?.remind_at
    ? manilaDateTimeParts(existing.remind_at)
    : null
  const initialType = existing?.type || defaultType
  const [title, setTitle] = useState(existing?.title || '')
  const [date, setDate] = useState(reminderDateTime?.date || existing?.date || todayISO())
  const [time, setTime] = useState(
    reminderDateTime?.time ?? existing?.time ?? (initialType === 'Reminder' ? '' : '09:00')
  )
  const [type, setType] = useState(initialType)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function submit(e) {
    e.preventDefault()
    if (!title.trim() || saving) return
    setSaving(true)
    setError('')
    try {
      if (existing?.reminderId || existing?.id) {
        await updateReminder(existing.reminderId || existing.id, { title, date, time })
      } else {
        await addEvent({ title: title.trim(), date, time, type })
      }
      onDone()
    } catch (saveError) {
      setError(saveError.message || 'Could not save this schedule entry.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="authform" onSubmit={submit}>
      {error && <p role="alert" style={{ color: '#ef4444' }}>{error}</p>}
      <label>
        Title
        <input value={title} onChange={(e) => setTitle(e.target.value)} required placeholder="e.g. Databases lecture" />
      </label>
      <div className="field-row">
        <div className="field">
          <label>Date</label>
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} required />
        </div>
        <div className="field">
          <label>{type === 'Reminder' ? 'Time (optional)' : 'Time'}</label>
          <input
            type="time"
            value={time}
            onChange={(e) => setTime(e.target.value)}
            required={type !== 'Reminder'}
          />
        </div>
      </div>
      {defaultType !== 'Reminder' && !existing && (
        <div className="field">
          <label>Type</label>
          <select
            value={type}
            onChange={(e) => {
              const nextType = e.target.value
              setType(nextType)
              setTime((currentTime) => (
                nextType === 'Reminder' ? '' : currentTime || '09:00'
              ))
            }}
          >
            <option>Class</option>
            <option>Study</option>
            <option>Exam</option>
            <option>Reminder</option>
          </select>
        </div>
      )}
      <div className="modal-actions">
        <button type="button" className="btn btn-ghost" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="btn btn-accent" disabled={saving}>
          {saving ? 'Saving...' : existing ? 'Save changes' : 'Add entry'}
        </button>
      </div>
    </form>
  )
}
