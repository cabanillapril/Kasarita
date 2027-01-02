import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useApp, useStudyTimer } from '../context/store.jsx'
import {
  Timer, Play, Pause, RotateCcw, CheckCircle2, Target, TrendingUp, Square, Flame
} from 'lucide-react'
import { DEFAULT_SUBJECT_ACCENT_COLOR, getSubjectColors } from '../subjectConfig.js'

const DURATIONS = [
  { label: '10 min', minutes: 10, desc: 'Rest & Review' },
  { label: '15 min', minutes: 15, desc: 'Quick Burst' },
  { label: '25 min', minutes: 25, desc: 'Focus session' },
  { label: '90 min', minutes: 90, desc: 'Deep Work' }
]
const POMODORO_FOCUS_MINUTES = 25
const POMODORO_SHORT_BREAK_MINUTES = 5
const POMODORO_LONG_BREAK_MINUTES = 20

function fmt(secs) {
  const m = Math.floor(secs / 60).toString().padStart(2, '0')
  const s = (secs % 60).toString().padStart(2, '0')
  return `${m}:${s}`
}

function CircleTimer({
  secondsLeft,
  totalSeconds,
  subject,
  subjectColor,
  durationMinutes,
  isRunning,
  startedAt,
  pausedSeconds = 0
}) {
  const [clockNow, setClockNow] = useState(Date.now())

  useEffect(() => {
    if (!isRunning) return

    const updateClock = () => setClockNow(Date.now())
    updateClock()
    const interval = setInterval(updateClock, 1000)
    document.addEventListener('visibilitychange', updateClock)
    return () => {
      clearInterval(interval)
      document.removeEventListener('visibilitychange', updateClock)
    }
  }, [isRunning, startedAt])

  const displayedSecondsLeft = isRunning && startedAt
    ? Math.max(
        0,
        totalSeconds - Math.max(
          0,
          Math.floor((clockNow - Date.parse(startedAt)) / 1000) - Number(pausedSeconds)
        )
      )
    : secondsLeft
  const durationInfo = DURATIONS.find((duration) => duration.minutes === durationMinutes)
  const pct = totalSeconds > 0 ? displayedSecondsLeft / totalSeconds : 1
  const radius = 100
  const circumference = 2 * Math.PI * radius
  const offset = circumference * (1 - pct)

  return (
    <div className="timer-ring-container">
      <svg width="240" height="240" viewBox="0 0 240 240">
        {/* Track */}
        <circle cx="120" cy="120" r={radius} fill="none" stroke="rgba(255,255,255,0.06)" strokeWidth="12" />
        {/* Progress */}
        <circle
          cx="120" cy="120" r={radius}
          fill="none"
          stroke={subjectColor}
          strokeWidth="12"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
          transform="rotate(-90 120 120)"
          style={{ transition: 'stroke-dashoffset 0.18s linear' }}
        />
      </svg>
      <div className="timer-ring-center">
        <div style={{ fontSize: '0.8rem', color: subjectColor, marginBottom: '0.25rem', fontWeight: '600' }}>
          {subject}
        </div>
        <div className="timer-digits">{fmt(displayedSecondsLeft)}</div>
        <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
          {pct === 0 ? 'Done' : 'remaining'}
        </div>
        <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
          {durationMinutes} min{durationInfo ? ` · ${durationInfo.desc}` : ' session'}
        </div>
      </div>
    </div>
  )
}

export default function Study() {
  const { studyTimer, studySessionStarting } = useStudyTimer()
  const {
    startStudySession,
    pauseStudySession,
    resumeStudySession,
    stopStudySession,
    cancelStudySession,
    subjects: subjectRecords,
    userData
  } = useApp()

  const subjects = useMemo(() => {
    const activeSubjects = subjectRecords.filter((subject) => !subject.archived_at)
    const accentColor = userData?.appAccentColor || userData?.subjectAccentColor || DEFAULT_SUBJECT_ACCENT_COLOR
    const colors = getSubjectColors(activeSubjects.map((subject) => subject.name), accentColor)
    return activeSubjects.map((subject) => ({
      ...subject,
      ...colors[subject.name]
    }))
  }, [subjectRecords, userData?.appAccentColor, userData?.subjectAccentColor])
  const completedTaskCount = useMemo(
    () => userData?.tasks?.filter((task) => task.status === 'Done').length || 0,
    [userData?.tasks]
  )

  const [selectedSubjectId, setSelectedSubjectId] = useState('')
  const [selectedDuration, setSelectedDuration] = useState(25)
  const [customHours, setCustomHours] = useState('0')
  const [customMinutes, setCustomMinutes] = useState('25')
  const [isCustomDuration, setIsCustomDuration] = useState(false)
  const [pomodoroMode, setPomodoroMode] = useState(false)
  const [pomodoroSubjectId, setPomodoroSubjectId] = useState('')
  const [pomodoroCycles, setPomodoroCycles] = useState(0)
  const [pomodoroBreak, setPomodoroBreak] = useState(null)
  const [pomodoroClock, setPomodoroClock] = useState(Date.now())
  const handledCompletionRef = useRef(null)

  const hoursValue = Number(customHours)
  const minutesValue = Number(customMinutes)
  const customDurationMinutes = hoursValue * 60 + minutesValue
  const customDurationIsValid = Number.isInteger(hoursValue)
    && Number.isInteger(minutesValue)
    && hoursValue >= 0
    && hoursValue <= 4
    && minutesValue >= 0
    && minutesValue <= 59
    && customDurationMinutes >= 1
    && customDurationMinutes <= 240
  const activeDuration = pomodoroMode
    ? POMODORO_FOCUS_MINUTES
    : isCustomDuration && customDurationIsValid
      ? customDurationMinutes
      : selectedDuration
  const canStart = Boolean(selectedSubjectId)
    && (!isCustomDuration || customDurationIsValid)
  const breakSecondsLeft = pomodoroBreak
    ? Math.max(
        0,
        pomodoroBreak.minutes * 60 - Math.floor((pomodoroClock - pomodoroBreak.startedAt) / 1000)
      )
    : 0

  useEffect(() => {
    if (!subjects.some((subject) => subject.id === selectedSubjectId)) {
      setSelectedSubjectId(subjects[0]?.id || '')
    }
  }, [subjects, selectedSubjectId])

  const isIdle = !studyTimer.sessionId && !studyTimer.isFinished
  const isFinished = studyTimer.isFinished
  const hasSession = Boolean(studyTimer.sessionId)
  const controlsLocked = hasSession || Boolean(pomodoroBreak)

  useEffect(() => {
    if (!pomodoroBreak) return undefined
    const timer = setInterval(() => setPomodoroClock(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [pomodoroBreak])

  useEffect(() => {
    if (!studyTimer.isFinished || !studyTimer.pomodoro) return
    const completedId = studyTimer.id
    if (!completedId || handledCompletionRef.current === completedId) return
    handledCompletionRef.current = completedId

    if (
      Number(studyTimer.minutes) < POMODORO_FOCUS_MINUTES ||
      Number(studyTimer.durationMinutes) !== POMODORO_FOCUS_MINUTES
    ) return

    const completedCycles = pomodoroCycles + 1
    setPomodoroCycles(completedCycles)
    setPomodoroMode(true)
    setPomodoroSubjectId(studyTimer.subjectId || selectedSubjectId)
    setPomodoroBreak({
      minutes: completedCycles % 4 === 0
        ? POMODORO_LONG_BREAK_MINUTES
        : POMODORO_SHORT_BREAK_MINUTES,
      startedAt: Date.now()
    })
    setPomodoroClock(Date.now())
  }, [
    studyTimer.isFinished,
    studyTimer.pomodoro,
    studyTimer.id,
    studyTimer.minutes,
    studyTimer.durationMinutes,
    studyTimer.subjectId,
    pomodoroCycles,
    selectedSubjectId
  ])

  useEffect(() => {
    if (!pomodoroBreak || breakSecondsLeft > 0) return
    const subjectId = pomodoroSubjectId || selectedSubjectId
    setPomodoroBreak(null)
    if (subjectId) void startStudySession(subjectId, POMODORO_FOCUS_MINUTES, null, true)
  }, [pomodoroBreak, breakSecondsLeft, pomodoroSubjectId, selectedSubjectId, startStudySession])

  const subjectTime = userData?.gamification?.subjectTime || {}
  const totalMinutes = Object.values(subjectTime).reduce((a, b) => a + b, 0)
  const activeSubject = subjects.find((subject) =>
    subject.id === (isIdle ? selectedSubjectId : studyTimer.subjectId)
  ) || subjects[0]

  function handleStart() {
    if (pomodoroMode || studyTimer.pomodoro) setPomodoroSubjectId(selectedSubjectId)
    startStudySession(selectedSubjectId, activeDuration, null, pomodoroMode)
  }

  function startNextPomodoroFocus() {
    const subjectId = pomodoroSubjectId || selectedSubjectId
    setPomodoroBreak(null)
    if (subjectId) void startStudySession(subjectId, POMODORO_FOCUS_MINUTES, null, true)
  }

  async function handleStop() {
    await stopStudySession()
  }

  async function handleCancel() {
    await cancelStudySession()
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.75rem' }}>
      {/* Header */}
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-title-group">
          <h1 style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
            <Timer color="var(--accent-violet)" /> Study Focus Timer
          </h1>
          <p className="page-subtitle">Use focused study sessions to earn XP and build your streak.</p>
        </div>
      </div>

      {/* Stats Row */}
      <div className="grid-4" data-tour="study-stats">
        <div className="glass-card stat-mini" style={{ borderColor: 'rgba(139,92,246,0.3)' }}>
          <TrendingUp size={20} color="var(--accent-violet)" />
          <div>
            <div className="stat-val">{totalMinutes}m</div>
            <div className="stat-lbl">Total Studied</div>
          </div>
        </div>
        <div className="glass-card stat-mini" style={{ borderColor: 'rgba(139,92,246,0.3)' }}>
          <Flame size={20} color="var(--accent-violet)" />
          <div>
            <div className="stat-val">{userData?.gamification?.streak || 0} days</div>
            <div className="stat-lbl">Study Streak</div>
          </div>
        </div>
        <div className="glass-card stat-mini" style={{ borderColor: 'rgba(139,92,246,0.3)' }}>
          <Target size={20} color="var(--accent-violet)" />
          <div>
            <div className="stat-val">{Math.floor(totalMinutes / 25)}</div>
            <div className="stat-lbl">Pomodoros Done</div>
          </div>
        </div>
        <div className="glass-card stat-mini" style={{ borderColor: 'rgba(139,92,246,0.3)' }}>
          <CheckCircle2 size={20} color="var(--accent-violet)" />
          <div>
            <div className="stat-val">{completedTaskCount}</div>
            <div className="stat-lbl">Tasks Completed</div>
          </div>
        </div>
      </div>

      <div className="grid-2">
        {/* Timer Panel */}
        <div className="glass-card" data-tour="study-timer" style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '1.5rem', padding: '2.5rem 2rem' }}>
          <CircleTimer
            secondsLeft={pomodoroBreak ? breakSecondsLeft : isIdle ? activeDuration * 60 : studyTimer.secondsLeft}
            totalSeconds={pomodoroBreak ? pomodoroBreak.minutes * 60 : (isIdle ? activeDuration : studyTimer.durationMinutes) * 60}
            subject={pomodoroBreak
              ? pomodoroBreak.minutes === POMODORO_LONG_BREAK_MINUTES ? 'Long break' : 'Short break'
              : isIdle ? activeSubject?.name || 'Choose a subject' : studyTimer.subject}
            subjectColor={activeSubject?.color || userData?.appAccentColor || userData?.subjectAccentColor || DEFAULT_SUBJECT_ACCENT_COLOR}
            durationMinutes={pomodoroBreak ? pomodoroBreak.minutes : isIdle ? activeDuration : studyTimer.durationMinutes}
            isRunning={Boolean(pomodoroBreak || (!isIdle && studyTimer.isRunning))}
            startedAt={studyTimer.started_at}
            pausedSeconds={studyTimer.paused_seconds}
          />

          {/* Controls */}
          <div style={{ display: 'flex', gap: '1rem', alignItems: 'center' }}>
            {pomodoroBreak ? (
              <button
                className="btn btn-emerald"
                onClick={startNextPomodoroFocus}
                style={{ padding: '0.85rem 1.75rem', fontSize: '1rem' }}
              >
                <Play size={18} /> Skip break
              </button>
            ) : isFinished ? (
              <button
                id="timer-restart-btn"
                className="btn btn-emerald"
                onClick={handleStart}
                disabled={!canStart}
                style={{ padding: '0.85rem 2rem', fontSize: '1rem' }}
              >
                <RotateCcw size={18} /> Start New Session
              </button>
            ) : studyTimer.isRunning ? (
              <>
                <button
                  id="timer-pause-btn"
                  className="btn btn-ghost"
                  onClick={pauseStudySession}
                  style={{ padding: '0.85rem 1.75rem', fontSize: '1rem' }}
                >
                  <Pause size={18} /> Pause
                </button>
                <button
                  id="timer-stop-btn"
                  className="btn btn-ghost"
                  onClick={handleStop}
                  style={{ padding: '0.85rem 1rem' }}
                  title="Stop and save session"
                >
                  <Square size={16} /> Stop
                </button>
                <button
                  id="timer-cancel-btn"
                  className="btn btn-ghost"
                  onClick={handleCancel}
                  style={{ padding: '0.85rem 1rem' }}
                  title="Cancel without saving"
                >
                  <RotateCcw size={18} />
                </button>
              </>
            ) : hasSession ? (
              <>
                <button
                  id="timer-resume-btn"
                  className="btn btn-emerald"
                  onClick={resumeStudySession}
                  style={{ padding: '0.85rem 1.75rem', fontSize: '1rem' }}
                >
                  <Play size={18} /> Resume
                </button>
                <button
                  id="timer-stop-btn"
                  className="btn btn-ghost"
                  onClick={handleStop}
                  style={{ padding: '0.85rem 1rem' }}
                  title="Stop and save session"
                >
                  <Square size={16} /> Stop
                </button>
                <button
                  id="timer-cancel-btn"
                  className="btn btn-ghost"
                  onClick={handleCancel}
                  style={{ padding: '0.85rem 1rem' }}
                  title="Cancel without saving"
                >
                  <RotateCcw size={18} />
                </button>
              </>
            ) : (
              <button
                id="timer-start-btn"
                className="btn btn-emerald"
                onClick={handleStart}
                disabled={!canStart}
                style={{ padding: '0.85rem 2rem', fontSize: '1rem' }}
              >
                <Play size={18} /> Start Session
              </button>
            )}
          </div>

          {studySessionStarting && (
            <div role="status" aria-live="polite" style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
              Starting session…
            </div>
          )}

          {pomodoroBreak ? (
            <div role="status" aria-live="polite" style={{ color: 'var(--text-muted)', fontSize: '0.85rem', textAlign: 'center' }}>
              {pomodoroBreak.minutes === POMODORO_LONG_BREAK_MINUTES
                ? 'Four focus sessions complete. Take a longer break.'
                : 'Take a short break, then your next focus session will start.'}
            </div>
          ) : isFinished && (
            <div style={{ textAlign: 'center', padding: '1rem', background: 'rgba(139,92,246,0.1)', borderRadius: 'var(--radius-md)', border: '1px solid rgba(139,92,246,0.3)', width: '100%' }}>
              <CheckCircle2 size={24} color="var(--accent-violet)" style={{ marginBottom: '0.25rem' }} />
              <div style={{ fontWeight: '700', color: 'var(--accent-violet)' }}>Session Complete!</div>
              <div style={{ fontSize: '0.85rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>Your session has been saved to your progress.</div>
            </div>
          )}
        </div>

        {/* Setup Panel */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
          {/* Subject Select */}
          <div className="glass-card">
            <h3 style={{ marginBottom: '1rem', fontSize: '1rem' }}>Choose Subject</h3>
            <div className="subject-grid" data-tour="study-subjects">
              {subjects.map((sub) => (
                <button
                  key={sub.id}
                  id={`subject-${sub.name.toLowerCase()}`}
                  className={`subject-btn ${selectedSubjectId === sub.id ? 'active' : ''}`}
                  style={selectedSubjectId === sub.id
                    ? { background: sub.gradient, borderColor: 'transparent', color: 'white' }
                    : { borderColor: sub.color, color: sub.color }}
                  onClick={() => setSelectedSubjectId(sub.id)}
                >
                  <span>{sub.name}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Duration Select */}
          <div className="glass-card">
            <h3 style={{ marginBottom: '1rem', fontSize: '1rem' }}>Set Duration</h3>
            <div className="duration-grid" data-tour="study-duration">
              {DURATIONS.map((d) => (
                <button
                  key={d.minutes}
                  id={`duration-${d.minutes}`}
                  className={`duration-btn ${!pomodoroMode && !isCustomDuration && selectedDuration === d.minutes ? 'active' : ''}`}
                  disabled={controlsLocked}
                  onClick={() => {
                    setSelectedDuration(d.minutes)
                    setIsCustomDuration(false)
                    setPomodoroMode(false)
                  }}
                >
                  <span className="duration-label">{d.label}</span>
                  <span className="duration-desc">{d.desc}</span>
                </button>
              ))}
              <button
                id="duration-pomodoro"
                className={`duration-btn ${pomodoroMode ? 'active' : ''}`}
                disabled={controlsLocked}
                onClick={() => {
                  setIsCustomDuration(false)
                  setPomodoroMode(true)
                }}
              >
                <span className="duration-label">Pomodoro</span>
                <span className="duration-desc">25 min focus · planned breaks</span>
              </button>
              <button
                id="duration-custom"
                className={`duration-btn ${isCustomDuration ? 'active' : ''}`}
                disabled={controlsLocked}
                onClick={() => {
                  setIsCustomDuration(true)
                  setPomodoroMode(false)
                }}
              >
                <span className="duration-label">Custom</span>
                <span className="duration-desc">Set your own time</span>
              </button>
            </div>
            {isCustomDuration && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', marginTop: '1rem' }}>
                <div style={{ fontSize: '0.85rem', fontWeight: '600' }}>Custom duration</div>
                <div className="custom-duration-fields">
                  <label>
                    Hours
                    <input
                      id="custom-duration-hours"
                      type="number"
                      min="0"
                      max="4"
                      step="1"
                      inputMode="numeric"
                      value={customHours}
                      disabled={controlsLocked}
                      onChange={(event) => setCustomHours(event.target.value)}
                    />
                  </label>
                  <label>
                    Minutes
                    <input
                      id="custom-duration-minutes"
                      type="number"
                      min="0"
                      max="59"
                      step="1"
                      inputMode="numeric"
                      value={customMinutes}
                      disabled={controlsLocked}
                      onChange={(event) => setCustomMinutes(event.target.value)}
                    />
                  </label>
                </div>
                {customDurationIsValid && (
                  <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem' }}>
                    Total: {customDurationMinutes} minutes
                  </div>
                )}
                {!customDurationIsValid && (
                  <div role="status" style={{ color: 'var(--accent-rose)', fontSize: '0.8rem' }}>
                    Choose a duration from 1 minute to 4 hours.
                  </div>
                )}
              </div>
            )}
          </div>

        </div>
      </div>

      {/* Subject Time Breakdown */}
      <div className="glass-card" data-tour="study-subject-time">
        <h3 style={{ marginBottom: '1.25rem' }}>Time Per Subject</h3>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
          {subjects.map((sub) => {
            const mins = subjectTime[sub.name] || 0
            const pct = totalMinutes > 0 ? (mins / totalMinutes) * 100 : 0
            return (
              <div key={sub.name} style={{ display: 'flex', alignItems: 'center', gap: '1rem' }}>
                <div style={{ width: '100px', display: 'flex', alignItems: 'center', gap: '0.4rem', color: sub.color, fontSize: '0.85rem', fontWeight: '600', flexShrink: 0 }}>
                  {sub.name}
                </div>
                <div className="xp-progress-bar" style={{ flex: 1, height: '8px' }}>
                  <div className="xp-progress-fill" style={{ width: `${pct}%`, background: sub.gradient }} />
                </div>
                <div style={{ width: '50px', textAlign: 'right', fontSize: '0.82rem', color: 'var(--text-muted)', flexShrink: 0 }}>
                  {mins}m
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
