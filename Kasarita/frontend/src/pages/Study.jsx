import React, { useEffect, useMemo, useState } from 'react'
import { useApp, useStudyTimer } from '../context/store.jsx'
import {
  Timer, Play, Pause, RotateCcw, CheckCircle2, Target, TrendingUp, Square, Flame
} from 'lucide-react'
import { DEFAULT_SUBJECT_ACCENT_COLOR, getSubjectColors } from '../subjectConfig.js'
import { createDefaultPomodoros, MAX_POMODOROS, validatePomodoroBlocks } from '../pomodoro.js'

const DURATIONS = [
  { label: '10 min', minutes: 10, desc: 'Rest & Review' },
  { label: '15 min', minutes: 15, desc: 'Quick Burst' },
  { label: '25 min', minutes: 25, desc: 'Focus session' },
  { label: '90 min', minutes: 90, desc: 'Deep Work' }
]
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
  pausedSeconds = 0,
  phaseLabel = ''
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
        <div style={{
          maxWidth: '100%',
          overflowWrap: 'anywhere',
          lineHeight: 1.15,
          fontSize: '0.8rem',
          color: subjectColor,
          marginBottom: '0.25rem',
          fontWeight: '600'
        }}>
          {subject}
        </div>
        <div className="timer-digits">{fmt(displayedSecondsLeft)}</div>
        <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
          {pct === 0 ? 'Done' : 'remaining'}
        </div>
        {phaseLabel && (
          <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
            {phaseLabel}
          </div>
        )}
        <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
          {durationMinutes} min{durationInfo ? ` · ${durationInfo.desc}` : ' session'}
        </div>
      </div>
    </div>
  )
}

export default function Study() {
  const { studyTimer, studySessionStarting, pomodoroProgram } = useStudyTimer()
  const {
    startStudySession,
    startPomodoroProgram,
    advancePomodoroBreak,
    pausePomodoroBreak,
    resumePomodoroBreak,
    cancelPomodoroProgram,
    pauseStudySession,
    resumeStudySession,
    stopStudySession,
    cancelStudySession,
    subjects: subjectRecords,
    studySessions,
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
  const [pomodoroCount, setPomodoroCount] = useState('1')
  const [pomodoroBlocks, setPomodoroBlocks] = useState(() => createDefaultPomodoros(1))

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
    ? Number(pomodoroBlocks[0]?.focusMinutes) || 25
    : isCustomDuration && customDurationIsValid
      ? customDurationMinutes
      : selectedDuration
  const canStart = Boolean(selectedSubjectId)
    && (!isCustomDuration || customDurationIsValid)
  const validPomodoroCount = Number.isInteger(Number(pomodoroCount))
    && Number(pomodoroCount) >= 1
    && Number(pomodoroCount) <= MAX_POMODOROS
    && Number(pomodoroCount) === pomodoroBlocks.length
  const pomodoroValidationError = validPomodoroCount
    ? validatePomodoroBlocks(pomodoroBlocks)
    : `Choose between 1 and ${MAX_POMODOROS} Pomodoros.`
  const canStartPomodoro = Boolean(selectedSubjectId) && !pomodoroValidationError

  useEffect(() => {
    if (!subjects.some((subject) => subject.id === selectedSubjectId)) {
      setSelectedSubjectId(subjects[0]?.id || '')
    }
  }, [subjects, selectedSubjectId])

  const isIdle = !studyTimer.sessionId && !studyTimer.isFinished && !studyTimer.isBreak
  const isFinished = studyTimer.isFinished
  const hasSession = Boolean(studyTimer.sessionId)
  const controlsLocked = hasSession || Boolean(pomodoroProgram)

  const subjectTime = userData?.gamification?.subjectTime || {}
  const totalMinutes = Object.values(subjectTime).reduce((a, b) => a + b, 0)
  const completedPomodoroCount = studySessions.filter((session) =>
    Boolean(session.pomodoro) &&
    Number(session.duration_minutes) > 0 &&
    Number(session.minutes) >= Number(session.duration_minutes)
  ).length
  const activeSubject = subjects.find((subject) =>
    subject.id === (isIdle ? selectedSubjectId : studyTimer.subjectId)
  ) || subjects[0]

  useEffect(() => {
    if (!pomodoroProgram) return
    setPomodoroMode(true)
    setPomodoroCount(String(pomodoroProgram.blocks.length))
    setPomodoroBlocks(pomodoroProgram.blocks.map((block) => ({ ...block })))
  }, [pomodoroProgram?.id])

  function updatePomodoroCount(value) {
    setPomodoroCount(value)
    const count = Number(value)
    if (!Number.isInteger(count) || count < 1 || count > MAX_POMODOROS) return
    setPomodoroBlocks((blocks) => Array.from(
      { length: count },
      (_, index) => blocks[index] || {
        name: `Pomodoro ${index + 1}`,
        focusMinutes: 25,
        breakMinutes: 5
      }
    ))
  }

  function updatePomodoroBlock(index, field, value) {
    setPomodoroBlocks((blocks) => blocks.map((block, blockIndex) => (
      blockIndex === index
        ? { ...block, [field]: value }
        : block
    )))
  }

  function handleStart() {
    if (pomodoroMode) {
      void startPomodoroProgram(selectedSubjectId, pomodoroBlocks.map((block) => ({
        ...block,
        focusMinutes: Number(block.focusMinutes),
        breakMinutes: Number(block.breakMinutes)
      })))
      return
    }
    startStudySession(selectedSubjectId, activeDuration)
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
      <div className="grid-4 study-stats-grid" data-tour="study-stats">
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
            <div className="stat-val">{completedPomodoroCount}</div>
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
        <div className="glass-card study-timer-panel" data-tour="study-timer">
          <CircleTimer
            secondsLeft={isIdle ? activeDuration * 60 : studyTimer.secondsLeft}
            totalSeconds={(isIdle ? activeDuration : studyTimer.durationMinutes) * 60}
            subject={studyTimer.isBreak ? 'Break' : isIdle ? activeSubject?.name || 'Choose a subject' : studyTimer.subject}
            subjectColor={activeSubject?.color || userData?.appAccentColor || userData?.subjectAccentColor || DEFAULT_SUBJECT_ACCENT_COLOR}
            durationMinutes={isIdle ? activeDuration : studyTimer.durationMinutes}
            isRunning={Boolean(!isIdle && studyTimer.isRunning)}
            startedAt={studyTimer.isBreak ? pomodoroProgram?.breakStartedAt : studyTimer.started_at}
            pausedSeconds={studyTimer.isBreak
              ? pomodoroProgram?.breakPausedSeconds
              : studyTimer.paused_seconds}
            phaseLabel={studyTimer.pomodoroName
              ? `${studyTimer.isBreak ? 'Break' : `Focus ${studyTimer.pomodoroIndex + 1} of ${studyTimer.pomodoroCount}`} · ${studyTimer.pomodoroName}`
              : ''}
          />

          {/* Controls */}
          <div className="study-timer-controls">
            {studyTimer.isBreak ? (
              <>
                <button
                  id={studyTimer.isRunning ? 'pomodoro-break-pause-btn' : 'pomodoro-break-resume-btn'}
                  className={studyTimer.isRunning ? 'btn btn-ghost' : 'btn btn-emerald'}
                  onClick={studyTimer.isRunning ? pausePomodoroBreak : resumePomodoroBreak}
                  style={{ padding: '0.85rem 1.25rem', fontSize: '1rem' }}
                >
                  {studyTimer.isRunning ? <><Pause size={18} /> Pause Break</> : <><Play size={18} /> Resume Break</>}
                </button>
                <button
                  id="pomodoro-skip-break-btn"
                  className="btn btn-emerald"
                  onClick={() => void advancePomodoroBreak(pomodoroProgram.id, true)}
                  style={{ padding: '0.85rem 1.25rem', fontSize: '1rem' }}
                >
                  <Play size={18} /> Skip Break
                </button>
                <button
                  id="pomodoro-cancel-btn"
                  className="btn btn-ghost"
                  onClick={cancelPomodoroProgram}
                  style={{ padding: '0.85rem 1rem' }}
                  title="Cancel Pomodoro sequence and unlock timer modes"
                  aria-label="Cancel Pomodoro sequence and unlock timer modes"
                >
                  <RotateCcw size={18} /> Cancel Pomodoro
                </button>
              </>
            ) : pomodoroProgram && !hasSession ? (
              <button
                id="pomodoro-cancel-stale-btn"
                className="btn btn-ghost"
                onClick={() => void cancelPomodoroProgram()}
                style={{ padding: '0.85rem 1.25rem', fontSize: '1rem' }}
                title="Cancel the saved Pomodoro sequence and unlock timer modes"
              >
                <RotateCcw size={18} /> Cancel Pomodoro
              </button>
            ) : isFinished ? (
              <button
                id="timer-restart-btn"
                className="btn btn-emerald"
                onClick={handleStart}
                disabled={pomodoroMode ? !canStartPomodoro : !canStart}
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
                  onClick={pomodoroProgram ? () => void cancelPomodoroProgram() : handleCancel}
                  style={{ padding: '0.85rem 1rem' }}
                  title={pomodoroProgram
                    ? 'Cancel Pomodoro sequence and focus session'
                    : 'Cancel without saving'}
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
                  onClick={pomodoroProgram ? () => void cancelPomodoroProgram() : handleCancel}
                  style={{ padding: '0.85rem 1rem' }}
                  title={pomodoroProgram
                    ? 'Cancel Pomodoro sequence and focus session'
                    : 'Cancel without saving'}
                >
                  <RotateCcw size={18} />
                </button>
              </>
            ) : (
              <button
                id="timer-start-btn"
                className="btn btn-emerald"
                onClick={handleStart}
                disabled={pomodoroMode ? !canStartPomodoro : !canStart}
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

          {studyTimer.isBreak ? (
            <div role="status" aria-live="polite" style={{ color: 'var(--text-muted)', fontSize: '0.85rem', textAlign: 'center' }}>
              {studyTimer.isRunning
                ? `Take a ${studyTimer.durationMinutes}-minute break. The next Pomodoro starts automatically.`
                : 'Break paused. Resume it or skip ahead to the next Pomodoro.'}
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
        <div className="study-setup-panel">
          {/* Subject Select */}
          <div className="glass-card study-setup-card">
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
          <div className="glass-card study-setup-card study-duration-card">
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
                <span className="duration-desc">Custom focus and break sequence</span>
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
            {pomodoroMode && (
              <div className="pomodoro-config" aria-label="Pomodoro sequence setup">
                <div className="pomodoro-config-note">
                  No break runs after the final focus session.
                </div>
                <label className="pomodoro-count-field">
                  Number of Pomodoros
                  <input
                    id="pomodoro-count"
                    type="number"
                    min="1"
                    max={MAX_POMODOROS}
                    step="1"
                    inputMode="numeric"
                    value={pomodoroCount}
                    disabled={controlsLocked}
                    onChange={(event) => updatePomodoroCount(event.target.value)}
                  />
                </label>
                {pomodoroBlocks.map((block, index) => (
                  <fieldset className="pomodoro-block-config" key={index} disabled={controlsLocked}>
                    <legend>Pomodoro {index + 1}</legend>
                    <label>
                      Name
                      <input
                        id={`pomodoro-${index + 1}-name`}
                        type="text"
                        maxLength="60"
                        value={block.name}
                        onChange={(event) => updatePomodoroBlock(index, 'name', event.target.value)}
                      />
                    </label>
                    <div className="custom-duration-fields">
                      <label>
                        Focus minutes
                        <input
                          id={`pomodoro-${index + 1}-focus`}
                          type="number"
                          min="1"
                          max="240"
                          step="1"
                          inputMode="numeric"
                          value={block.focusMinutes}
                          onChange={(event) => updatePomodoroBlock(index, 'focusMinutes', event.target.value)}
                        />
                      </label>
                      <label>
                        Break minutes
                        <input
                          id={`pomodoro-${index + 1}-break`}
                          type="number"
                          min="0"
                          max="240"
                          step="1"
                          inputMode="numeric"
                          value={block.breakMinutes}
                          onChange={(event) => updatePomodoroBlock(index, 'breakMinutes', event.target.value)}
                        />
                      </label>
                    </div>
                  </fieldset>
                ))}
                {pomodoroValidationError && (
                  <div role="alert" style={{ color: 'var(--accent-rose)', fontSize: '0.8rem' }}>
                    {pomodoroValidationError}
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
              <div key={sub.name} className="study-subject-time-row">
                <div className="study-subject-time-name" style={{ color: sub.color }}>
                  {sub.name}
                </div>
                <div className="xp-progress-bar study-subject-time-track">
                  <div className="xp-progress-fill" style={{ width: `${pct}%`, background: sub.gradient }} />
                </div>
                <div className="study-subject-time-value">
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
