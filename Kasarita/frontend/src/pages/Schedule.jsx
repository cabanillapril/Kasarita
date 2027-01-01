import React from 'react'
import { Pencil, X } from 'lucide-react'
import { useApp } from '../context/store.jsx'
import { todayISO, fmtDate, manilaDateTimeParts } from '../utils.js'

export default function Schedule() {
  const { userData, reminders, openModal, deleteEvent, deleteReminder } = useApp()
  const events = [
    ...(userData.events || [])
      .filter((event) => event.type !== 'Reminder')
      .map((event) => ({ ...event, itemType: 'event' })),
    ...reminders
      .filter((reminder) => reminder.status !== 'completed')
      .map((reminder) => {
        const { date, time } = manilaDateTimeParts(reminder.remind_at)
        return {
          ...reminder,
          id: `reminder-${reminder.id}`,
          reminderId: reminder.id,
          date,
          time,
          type: 'Reminder',
          itemType: 'reminder'
        }
      })
  ].sort((a, b) => (a.date + a.time).localeCompare(b.date + b.time))

  const groups = {}
  const order = []
  events.forEach((e) => {
    if (!groups[e.date]) {
      groups[e.date] = []
      order.push(e.date)
    }
    groups[e.date].push(e)
  })

  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="page-title">Schedule &amp; reminders</h1>
          <div className="page-sub">Classes, study sessions, and reminders in one timeline.</div>
        </div>
        <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap' }}>
          <button className="btn btn-ghost" onClick={() => openModal('reminder')}>
            + New reminder
          </button>
          <button className="btn btn-accent" onClick={() => openModal('event')}>
            + New entry
          </button>
        </div>
      </div>
      <div className="panel">
        {order.length ? (
          order.map((date) => (
            <div className="tl-day" key={date}>
              <div className="tl-day-label">
                {date === todayISO() ? 'Today · ' : ''}
                {fmtDate(date)}
              </div>
              <div className="timeline">
                {groups[date].map((e) => (
                  <div className="tl-item" key={e.id}>
                    <div className="tl-time">{e.time}</div>
                    <div className="tl-title">
                      {e.title}{' '}
                      {e.itemType === 'reminder' && (
                        <button
                          className="icon-btn inline"
                          onClick={() => openModal('reminder', e)}
                          aria-label={`Edit reminder ${e.title}`}
                          title="Edit reminder"
                        >
                          <Pencil size={13} />
                        </button>
                      )}
                      <button
                        className="icon-btn danger inline"
                        onClick={() => e.itemType === 'reminder'
                          ? deleteReminder(e.reminderId)
                          : deleteEvent(e.id)}
                        aria-label={`Remove ${e.type.toLowerCase()} ${e.title}`}
                      >
                        <X size={13} />
                      </button>
                    </div>
                    <div className="tl-type">{e.type}</div>
                  </div>
                ))}
              </div>
            </div>
          ))
        ) : (
          <div className="empty">Nothing scheduled. Add a class, study session, or reminder.</div>
        )}
      </div>
    </>
  )
}
