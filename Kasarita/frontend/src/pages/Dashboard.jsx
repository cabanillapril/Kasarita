import React, { useState, useEffect } from 'react'
import { useApp } from '../context/store.jsx'
import { Sparkles, Check, CheckCircle2, Flame, Timer, ArrowRight, Trophy, BookOpen, ChevronLeft, ChevronRight, Lightbulb, Bell, Plus, Pencil, Trash2 } from 'lucide-react'
import { fmtDate, fmtDateTime, sortTasksByPriorityAndDueDate } from '../utils.js'
import { getLevelTitle } from '../levelTitles.js'

const STUDENT_FACTS = [
  { emoji: '🔁', fact: 'Study tip: close your notes and try to recall the key ideas before checking what you missed.' },
  { emoji: '📅', fact: 'Study tip: reviewing material across several days helps you remember it longer than cramming it all at once.' },
  { emoji: '🗣️', fact: 'Study tip: explain a new idea in your own words. If you get stuck, you have found a useful point to review.' },
  { emoji: '🎯', fact: 'Study tip: set a specific goal for each study block, such as solving three practice problems.' },
  { emoji: '🔀', fact: 'Study tip: mix related problem types during practice so you learn when to use each method.' },
  { emoji: '💤', fact: 'Sleep helps the brain organize and strengthen memories formed while learning.' },
  { emoji: '✍️', fact: 'Study tip: after reading a section, write a short summary from memory, then compare it with your notes.' },
  { emoji: '⏱️', fact: 'Study tip: try a focused work block followed by a short break, and adjust the timing to what helps you focus.' },
  { emoji: '✅', fact: 'Study tip: when checking an answer, explain why it is correct instead of only memorizing the result.' },
  { emoji: '📵', fact: 'Study tip: silencing nonessential notifications can reduce interruptions during a focus block.' },
  { emoji: '🧩', fact: 'Study tip: break a large assignment into small actions, then choose the next action you can finish.' },
  { emoji: '🔎', fact: 'Study tip: when you get stuck, name the exact step or idea that is confusing before searching for help.' },
  { emoji: '🌙', fact: 'A day on Venus lasts about 243 Earth days, while a year there lasts about 225 Earth days.' },
  { emoji: '🐙', fact: 'An octopus has three hearts: two move blood to the gills, and one moves it to the rest of the body.' },
  { emoji: '❄️', fact: 'Liquid water is densest at about 4°C, which is why colder water and ice behave differently in lakes.' },
  { emoji: '🦇', fact: 'Bats are the only mammals capable of sustained powered flight.' },
  { emoji: '🌊', fact: 'The Pacific Ocean covers more area than all of Earth’s land combined.' },
  { emoji: '☀️', fact: 'Sunlight takes about eight minutes and twenty seconds to travel from the Sun to Earth.' },
  { emoji: '🌍', fact: 'At the equator, Earth’s rotation carries the surface at roughly 1,670 kilometers per hour.' },
  { emoji: '🏜️', fact: 'Antarctica is the world’s largest desert because deserts are defined by very low precipitation.' },
  { emoji: '🍓', fact: 'Botanically, bananas are berries, while strawberries are not classified as true berries.' },
  { emoji: '🐝', fact: 'Honeybees use a “waggle dance” to share information about the direction and distance of food.' },
  { emoji: '🌩️', fact: 'A lightning channel can heat nearby air to temperatures several times hotter than the Sun’s surface.' },
  { emoji: '📖', fact: 'The first modern Olympic Games were held in Athens in 1896.' }
]

export default function Dashboard() {
  const {
    currentUser,
    reminders,
    remindersLoadError,
    markReminderDone,
    deleteReminder,
    level,
    xp,
    currentLevelXp,
    xpToNextLevel,
    userData,
    subjects,
    toggleTask,
    startStudySession,
    setRoute,
    openModal
  } = useApp()

  const [factIndex, setFactIndex] = useState(() => Math.floor(Math.random() * STUDENT_FACTS.length))
  const [factFading, setFactFading] = useState(false)

  useEffect(() => {
    const interval = setInterval(() => rotateFact(1), 12000)
    return () => clearInterval(interval)
  }, [factIndex])

  function rotateFact(dir) {
    setFactFading(true)
    setTimeout(() => {
      setFactIndex((i) => (i + dir + STUDENT_FACTS.length) % STUDENT_FACTS.length)
      setFactFading(false)
    }, 250)
  }

  const tasks = userData?.tasks || []
  const todayTasks = sortTasksByPriorityAndDueDate(tasks.filter((t) => t.status !== 'Done'))
  const completedToday = tasks.filter((t) => t.status === 'Done')
  const completionRate = tasks.length > 0 ? Math.round((completedToday.length / tasks.length) * 100) : 0
  const quests = userData?.gamification?.quests || []
  const messages = userData?.messages || []
  const recentMessages = messages.slice(-3)
  const sortedReminders = [...reminders].sort((a, b) =>
    Number(a.status === 'completed') - Number(b.status === 'completed') ||
    (a.remind_at || '9999-12-31').localeCompare(b.remind_at || '9999-12-31')
  )

  function sentenceCase(value) {
    const text = value.trim().toLocaleLowerCase()
    return text ? text[0].toLocaleUpperCase() + text.slice(1) : text
  }

  function startDashboardFocusSession() {
    const subject = subjects.find((item) => item.name.toLowerCase() === 'coding') || subjects[0]
    if (subject) startStudySession(subject.id, 25)
    setRoute('study')
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.75rem' }}>
      {/* Header Greeting */}
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-title-group">
          <h1>Welcome back, {currentUser?.name?.split(' ')[0] || 'Student'}! </h1>
          <p className="page-subtitle">Here is your study command center and learning progress for today.</p>
        </div>
        <button className="btn btn-primary" data-tour="dashboard-focus" onClick={startDashboardFocusSession}>
          <Timer size={18} />
          Start 25m Focus Session
        </button>
      </div>

      {/* Top XP Banner & Streak Card */}
      <div className="grid-3">
        {/* Level & XP Banner */}
        <div className="xp-banner" data-tour="dashboard-level" style={{ gridColumn: 'span 2' }}>
          <div className="xp-level-badge">
            <span className="lbl">LEVEL</span>
            <span className="num">{level}</span>
          </div>
          <div className="xp-details">
            <div className="xp-header">
              <span style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', color: 'var(--text-main)' }}>
                <Trophy size={16} color="var(--accent-violet)" /> Level {level} · {getLevelTitle(level)}
              </span>
              <span style={{ color: 'var(--accent-violet)' }}>{currentLevelXp} / {xpToNextLevel} XP</span>
            </div>
            <div className="xp-progress-bar">
              <div
                className="xp-progress-fill"
                style={{ width: `${Math.min(100, (currentLevelXp / xpToNextLevel) * 100)}%` }}
              />
            </div>
            <div style={{ marginTop: '0.5rem', fontSize: '0.8rem', color: 'var(--text-muted)' }}>
              Earn {xpToNextLevel - currentLevelXp} more XP to reach Level {level + 1}!
            </div>
          </div>
        </div>

        {/* Streak & Today's Progress Card */}
        <div className="glass-card streak-card" data-tour="dashboard-streak" style={{ flexDirection: 'column', alignItems: 'flex-start', justifyContent: 'center' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
            <Flame className="flame-icon" size={36} color="var(--accent-violet)" />
            <div>
              <div style={{ fontSize: '1.5rem', fontWeight: '800', color: 'var(--accent-violet)' }}>
                {userData?.gamification?.streak || 0} Days
              </div>
              <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>Study Streak Active</div>
            </div>
          </div>
          <div style={{ width: '100%', marginTop: '1rem', paddingTop: '0.75rem', borderTop: '1px solid var(--border-card)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.85rem', marginBottom: '0.3rem' }}>
              <span>Today's Task Progress</span>
              <span style={{ fontWeight: '700', color: 'var(--accent-violet)' }}>{completionRate}%</span>
            </div>
            <div className="xp-progress-bar" style={{ height: '8px' }}>
              <div className="xp-progress-fill" style={{ width: `${completionRate}%` }} />
            </div>
          </div>
        </div>
      </div>

      {/* Main Dashboard Grid */}
      <div className="grid-2">
        {/* Today's Tasks */}
        <div className="glass-card" data-tour="dashboard-priority-tasks">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.25rem' }}>
            <h3 style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <BookOpen size={20} color="var(--accent-indigo)" /> Today's Priority Tasks
            </h3>
            <button
              className="icon-btn"
              onClick={() => openModal('task')}
              aria-label="Add task"
              title="Add task"
            >
              <Plus size={16} />
            </button>
          </div>

          {todayTasks.length === 0 ? (
            <div style={{ textAlign: 'center', padding: '2rem 1rem', color: 'var(--text-muted)' }}>
              <CheckCircle2 size={36} color="var(--accent-violet)" style={{ margin: '0 auto 0.5rem', display: 'block' }} />
              All caught up! All tasks completed today.
            </div>
          ) : (
            todayTasks.slice(0, 4).map((task, index) => (
              <div key={task.id} className="task-item">
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
                  <button
                    type="button"
                    className="task-checkbox"
                    onClick={() => toggleTask(task.id)}
                    aria-label={task.isSaving ? `Saving ${task.title}` : `Mark ${task.title} complete`}
                    disabled={task.isSaving}
                  >
                  </button>
                  <div>
                    {index === 0 && <span className="next-task-label">Next up</span>}
                    <div style={{ fontWeight: '600', fontSize: '0.95rem' }}>{task.title}</div>
                    <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                      {task.subject || task.category || 'General'} • {task.due ? `Due ${task.due}` : 'No deadline'}
                      {task.isSaving && ' • Saving...'}
                    </div>
                  </div>
                </div>
                <span className={`badge badge-${(task.priority || 'medium').toLowerCase()}`}>
                  {task.priority}
                </span>
              </div>
            ))
          )}

          {tasks.length > 4 && (
            <button
              className="btn btn-ghost"
              style={{ width: '100%', marginTop: '0.75rem', justifyContent: 'center' }}
              onClick={() => setRoute('tasks')}
            >
              View all {tasks.length} tasks <ArrowRight size={16} />
            </button>
          )}
        </div>

        {/* Daily and weekly quests */}
        <div className="glass-card" data-tour="dashboard-quests">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.25rem' }}>
            <h3 style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <Sparkles size={20} color="var(--accent-violet)" /> Quests
            </h3>
            <span style={{ fontSize: '0.8rem', color: 'var(--accent-violet)', fontWeight: '700' }}>
              Bonus XP Available
            </span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            {quests.map((quest) => (
              <div
                key={quest.id}
                className={`dashboard-quest${quest.completed ? ' completed' : ''}`}
                style={{
                  padding: '0.85rem 1rem',
                  borderRadius: 'var(--radius-md)',
                  background: quest.completed ? 'rgba(139, 92, 246, 0.12)' : 'rgba(15, 23, 42, 0.6)',
                  border: quest.completed ? '1px solid rgba(139, 92, 246, 0.35)' : '1px solid var(--border-card)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between'
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
                  <div className={`task-checkbox ${quest.completed ? 'checked' : ''}`}>
                    {quest.completed && <Check size={16} strokeWidth={3} />}
                  </div>
                  <div>
                    <div style={{ fontWeight: '600', fontSize: '0.9rem' }}>{quest.title}</div>
                    <div style={{ color: 'var(--text-muted)', fontSize: '0.72rem' }}>
                      {quest.period} · {quest.progress}/{quest.target}
                    </div>
                  </div>
                </div>
                <span style={{ fontSize: '0.8rem', fontWeight: '700', color: 'var(--accent-violet)' }}>
                  +{quest.xpReward} XP
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <section className="glass-card" data-tour="dashboard-reminders" aria-labelledby="dashboard-reminders-title">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '1rem' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
            <Bell size={18} color="var(--accent-violet)" />
            <h2 id="dashboard-reminders-title" style={{ margin: 0, fontSize: '1.1rem' }}>Reminders</h2>
          </div>
          <button
            className="icon-btn"
            onClick={() => openModal('reminder')}
            aria-label="Add reminder"
            title="Add reminder"
          >
            <Plus size={16} />
          </button>
        </div>
        {remindersLoadError ? (
          <p style={{ color: 'var(--text-muted)', margin: 0 }}>Reminders could not be loaded. Please try again later.</p>
        ) : sortedReminders.length === 0 ? (
          <p style={{ color: 'var(--text-muted)', margin: 0 }}>No reminders yet.</p>
        ) : (
          <div className="dashboard-reminder-list" role="region" aria-label="Reminder list" tabIndex={0}>
            {sortedReminders.map((reminder) => (
              <div
                key={reminder.id}
                className={`dashboard-reminder-row${reminder.status === 'completed' ? ' completed' : ''}`}
              >
                <div className="dashboard-reminder-details">
                  <span className="dashboard-reminder-title">{sentenceCase(reminder.title)}</span>
                  <span className="dashboard-reminder-date">
                    {reminder.remind_at
                      ? (/^\d{4}-\d{2}-\d{2}$/.test(reminder.remind_at)
                        ? fmtDate(reminder.remind_at)
                        : fmtDateTime(reminder.remind_at))
                      : 'Date not set'}
                  </span>
                </div>
                <div className="dashboard-reminder-actions">
                  <button
                    className="icon-btn"
                    onClick={() => openModal('reminder', reminder)}
                    aria-label={`Edit ${sentenceCase(reminder.title)}`}
                    title="Edit reminder"
                  >
                    <Pencil size={15} />
                  </button>
                  {reminder.status === 'completed' ? (
                    <span className="dashboard-reminder-done">
                      <CheckCircle2 size={16} aria-hidden="true" /> Done
                    </span>
                  ) : (
                    <button
                      className="icon-btn"
                      onClick={() => markReminderDone(reminder.id)}
                      aria-label={`Mark ${sentenceCase(reminder.title)} as done`}
                      title="Mark as done"
                    >
                      <Check size={16} />
                    </button>
                  )}
                  <button
                    className="icon-btn danger"
                    onClick={() => deleteReminder(reminder.id)}
                    aria-label={`Delete ${sentenceCase(reminder.title)}`}
                    title="Delete reminder"
                  >
                    <Trash2 size={16} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Student tips and trivia */}
      <div className="funfact-card" data-tour="dashboard-funfact">
        <div className="funfact-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <Lightbulb size={17} color="var(--accent-violet)" />
            <span className="funfact-label">Did You Know?</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <span className="funfact-counter">{factIndex + 1} / {STUDENT_FACTS.length}</span>
            <button className="funfact-nav-btn" onClick={() => rotateFact(-1)} title="Previous fact">
              <ChevronLeft size={16} />
            </button>
            <button className="funfact-nav-btn" onClick={() => rotateFact(1)} title="Next fact">
              <ChevronRight size={16} />
            </button>
          </div>
        </div>

        <div className={`funfact-body ${factFading ? 'fading' : ''}`}>
          <span className="funfact-emoji">{STUDENT_FACTS[factIndex].emoji}</span>
          <p className="funfact-text">{STUDENT_FACTS[factIndex].fact}</p>
        </div>

        <div className="funfact-dots">
          {STUDENT_FACTS.map((_, i) => (
            <button
              key={i}
              className={`funfact-dot ${i === factIndex ? 'active' : ''}`}
              onClick={() => { setFactFading(true); setTimeout(() => { setFactIndex(i); setFactFading(false) }, 250) }}
              aria-label={`Fact ${i + 1}`}
            />
          ))}
        </div>
      </div>

      {/* Recent AI Companion Activity Stream */}
      <div className="glass-card" data-tour="dashboard-activity">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
          <h3>Recent Voice & AI Activity</h3>
          <button className="btn btn-ghost" style={{ padding: '0.4rem 0.8rem', fontSize: '0.8rem' }} onClick={() => setRoute('chat')}>
            Open Chat Companion <ArrowRight size={14} />
          </button>
        </div>

        {recentMessages.length === 0 ? (
          <p style={{ color: 'var(--text-muted)' }}>No recent activity. Press the button on your ESP32 device or type in Chat!</p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            {recentMessages.map((msg) => (
              <div
                key={msg.id}
                className="activity-entry"
                style={{
                  padding: '0.75rem 1rem',
                  borderRadius: 'var(--radius-md)',
                  background: 'rgba(15, 23, 42, 0.6)',
                  border: '1px solid var(--border-card)'
                }}
              >
                <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', marginBottom: '0.25rem' }}>
                  <span className={`source-tag ${msg.source === 'esp32' ? 'tag-esp32' : 'tag-web'}`}>
                    {msg.source === 'esp32' ? 'ESP32 Voice' : 'Web App'}
                  </span>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                    {new Date(msg.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  </span>
                </div>
                <div style={{ fontSize: '0.9rem' }}>{msg.content}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
