import React, { createContext, useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { uid, todayISO, fmtDate, cap, normalizeTaskPriority } from '../utils.js'
import { DEFAULT_SUBJECT_ACCENT_COLOR } from '../subjectConfig.js'
import {
  completePomodoroBreak,
  completePomodoroFocus,
  getPomodoroFocusBlock,
  getPomodoroBreakSecondsLeft,
  isPomodoroFocusComplete,
  validatePomodoroBlocks
} from '../pomodoro.js'

const STORAGE_KEY = 'kasarita_state_v3'
const THEME_STORAGE_KEY = 'kasarita_theme'
const ROUTE_STORAGE_KEY = 'kasarita_route'
const POMODORO_STORAGE_KEY = 'kasarita_pomodoro_v1'
const VALID_ROUTES = new Set(['dashboard', 'tasks', 'chat', 'study', 'progress', 'analytics', 'settings'])
const MAX_CACHED_MESSAGES = 100
const MAX_NOTIFICATIONS_PER_TYPE = 20
const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'
const WS_BASE = API_BASE.replace(/^http/, 'ws') + '/ws'
const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL || ''
const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY || ''
const DEFAULT_NOTIFICATION_PREFERENCES = {
  enabled: true,
  task: true,
  reminder: true,
  study: true,
  reward: true
}

function limitNotificationsByType(notifications) {
  const counts = new Map()
  return (Array.isArray(notifications) ? notifications : []).filter((notification) => {
    const type = notification?.type || 'other'
    const count = counts.get(type) || 0
    if (count >= MAX_NOTIFICATIONS_PER_TYPE) return false
    counts.set(type, count + 1)
    return true
  })
}

function isHexColor(value) {
  return typeof value === 'string' && /^#[\da-f]{6}$/i.test(value)
}

const AppContext = createContext(null)
const StudyTimerContext = createContext(null)
const studyTimerListeners = new Set()
let studyTimerState = {
  activeStudySession: null,
  studySessionStarting: false,
  lastCompletedSession: null,
  pomodoroProgram: null
}

function pomodoroStorageKey(userId) {
  return `${POMODORO_STORAGE_KEY}:${encodeURIComponent(userId)}`
}

export function clearLocalPomodoroPrograms() {
  const keyPrefix = `${POMODORO_STORAGE_KEY}:`
  for (let index = localStorage.length - 1; index >= 0; index -= 1) {
    const key = localStorage.key(index)
    if (key?.startsWith(keyPrefix)) localStorage.removeItem(key)
  }
  if (studyTimerState.pomodoroProgram) {
    updateStudyTimerState({ pomodoroProgram: null })
  }
}

function readPomodoroProgram(userId) {
  try {
    const raw = localStorage.getItem(pomodoroStorageKey(userId))
    if (!raw) return null
    const program = JSON.parse(raw)
    if (
      program?.userId !== userId ||
      typeof program.id !== 'string' ||
      !['focus', 'break'].includes(program.phase) ||
      !Number.isInteger(program.currentIndex) ||
      program.currentIndex < 0 ||
      program.currentIndex >= program.blocks?.length ||
      validatePomodoroBlocks(program.blocks)
    ) {
      throw new Error('Saved Pomodoro sequence is invalid.')
    }
    if (
      program.phase === 'break' &&
      (
        !Number.isFinite(Date.parse(program.breakStartedAt)) ||
        (program.breakPausedAt && !Number.isFinite(Date.parse(program.breakPausedAt))) ||
        !Number.isFinite(Number(program.breakPausedSeconds || 0)) ||
        Number(program.breakPausedSeconds || 0) < 0 ||
        Number(program.blocks[program.currentIndex].breakMinutes) < 1
      )
    ) {
      throw new Error('Saved Pomodoro break is invalid.')
    }
    return program
  } catch (error) {
    console.warn('Kasarita: could not restore the saved Pomodoro sequence.', error)
    localStorage.removeItem(pomodoroStorageKey(userId))
    return null
  }
}

function savePomodoroProgram(program, userId) {
  const storageUserId = userId || program?.userId
  if (!storageUserId) return
  try {
    if (program) {
      localStorage.setItem(pomodoroStorageKey(storageUserId), JSON.stringify(program))
    } else {
      localStorage.removeItem(pomodoroStorageKey(storageUserId))
    }
  } catch (error) {
    console.warn('Kasarita: could not persist the Pomodoro sequence.', error)
  }
}

function setPomodoroProgram(program, userId) {
  updateStudyTimerState({ pomodoroProgram: program })
  savePomodoroProgram(program, userId)
}

function updateStudyTimerState(update) {
  const next = typeof update === 'function' ? update(studyTimerState) : { ...studyTimerState, ...update }
  if (next === studyTimerState) return
  studyTimerState = next
  studyTimerListeners.forEach((listener) => listener())
}

function setActiveStudySession(update) {
  updateStudyTimerState((current) => {
    const activeStudySession = typeof update === 'function'
      ? update(current.activeStudySession)
      : update
    return activeStudySession === current.activeStudySession
      ? current
      : { ...current, activeStudySession }
  })
}

function setStudySessionStarting(studySessionStarting) {
  if (studyTimerState.studySessionStarting !== studySessionStarting) {
    updateStudyTimerState({ studySessionStarting })
  }
}

function setLastCompletedSession(lastCompletedSession) {
  if (studyTimerState.lastCompletedSession !== lastCompletedSession) {
    updateStudyTimerState({ lastCompletedSession })
  }
}

function createStudyTimer({ activeStudySession, lastCompletedSession, pomodoroProgram }) {
  if (pomodoroProgram?.phase === 'break' && !activeStudySession) {
    const block = pomodoroProgram.blocks[pomodoroProgram.currentIndex]
    if (block) {
      return {
        sessionId: null,
        subjectId: pomodoroProgram.subjectId,
        subject: 'Break',
        durationMinutes: block.breakMinutes,
        secondsLeft: getPomodoroBreakSecondsLeft(pomodoroProgram),
        isRunning: !pomodoroProgram.breakPausedAt,
        isFinished: false,
        isBreak: true,
        pomodoro: true,
        pomodoroName: block.name,
        pomodoroIndex: pomodoroProgram.currentIndex,
        pomodoroCount: pomodoroProgram.blocks.length
      }
    }
  }
  if (activeStudySession) {
    const start = Date.parse(activeStudySession.started_at)
    const stoppedAt = activeStudySession.paused_at
      ? Date.parse(activeStudySession.paused_at)
      : Date.now()
    const elapsed = Math.max(
      0,
      Math.floor((stoppedAt - start) / 1000) - Number(activeStudySession.paused_seconds || 0)
    )
    const durationMinutes = Number(activeStudySession.duration_minutes || 25)
    return {
      ...activeStudySession,
      sessionId: activeStudySession.id,
      subjectId: activeStudySession.subject_id,
      subject: activeStudySession.subject_name || 'Study',
      pomodoroName: pomodoroProgram?.phase === 'focus'
        ? pomodoroProgram.blocks[pomodoroProgram.currentIndex]?.name
        : null,
      pomodoroIndex: pomodoroProgram?.phase === 'focus' ? pomodoroProgram.currentIndex : null,
      pomodoroCount: pomodoroProgram?.phase === 'focus' ? pomodoroProgram.blocks.length : null,
      durationMinutes,
      isRunning: !activeStudySession.paused_at,
      secondsLeft: Math.max(0, durationMinutes * 60 - Math.min(elapsed, durationMinutes * 60)),
      isFinished: false
    }
  }
  if (lastCompletedSession) {
    return {
      ...lastCompletedSession,
      sessionId: null,
      subject: lastCompletedSession.subject_name || 'Study',
      durationMinutes: Number(lastCompletedSession.duration_minutes || 25),
      isRunning: false,
      secondsLeft: 0,
      isFinished: true
    }
  }
  return {
    sessionId: null,
    subject: 'Study',
    durationMinutes: 25,
    isRunning: false,
    secondsLeft: 25 * 60,
    isFinished: false
  }
}

function StudyTimerProvider({ children }) {
  const timerState = useSyncExternalStore(
    (listener) => {
      studyTimerListeners.add(listener)
      return () => studyTimerListeners.delete(listener)
    },
    () => studyTimerState,
    () => studyTimerState
  )
  const { stopStudySession, advancePomodoroBreak } = useApp()
  const studyTimer = createStudyTimer(timerState)

  useEffect(() => {
    const session = timerState.activeStudySession
    if (!session || session.paused_at) return
    let timerId
    function checkTimerAndStop() {
      const currentSession = studyTimerState.activeStudySession
      if (currentSession?.id !== session.id || currentSession.paused_at) return
      const remainingSeconds = createStudyTimer(studyTimerState).secondsLeft
      if (remainingSeconds > 0) {
        timerId = setTimeout(checkTimerAndStop, remainingSeconds * 1000 + 50)
        return
      }
      void stopStudySession(session.id)
    }
    timerId = setTimeout(
      checkTimerAndStop,
      Math.max(0, studyTimer.secondsLeft * 1000) + 50
    )
    return () => clearTimeout(timerId)
  }, [
    timerState.activeStudySession?.id,
    timerState.activeStudySession?.paused_at,
    studyTimer.secondsLeft,
    stopStudySession
  ])

  useEffect(() => {
    const program = timerState.pomodoroProgram
    if (program?.phase !== 'break' || program.breakPausedAt) return undefined
    const timerId = setTimeout(
      () => advancePomodoroBreak(program.id),
      getPomodoroBreakSecondsLeft(program) * 1000
    )
    return () => clearTimeout(timerId)
  }, [
    timerState.pomodoroProgram?.id,
    timerState.pomodoroProgram?.phase,
    timerState.pomodoroProgram?.breakStartedAt,
    timerState.pomodoroProgram?.breakPausedAt,
    timerState.pomodoroProgram?.breakPausedSeconds,
    advancePomodoroBreak
  ])

  return (
    <StudyTimerContext.Provider value={{
      studyTimer,
      studySessionStarting: timerState.studySessionStarting,
      pomodoroProgram: timerState.pomodoroProgram
    }}>
      {children}
    </StudyTimerContext.Provider>
  )
}

const INITIAL_ACHIEVEMENTS = [
  { id: 'ach_1', name: 'First Study', description: 'Complete your first study session.', xpReward: 50, unlocked: false, icon: '🎓' },
  { id: 'ach_2', name: 'Task Crusher', description: 'Complete 5 tasks in total.', xpReward: 100, unlocked: false, icon: '⚡' },
  { id: 'ach_3', name: 'Deep Focus', description: 'Complete a 30-minute focus session.', xpReward: 75, unlocked: false, icon: '🧠' },
  { id: 'ach_4', name: 'Streak Master', description: 'Maintain a 5-day study streak.', xpReward: 150, unlocked: false, icon: '🔥' },
  { id: 'ach_5', name: 'Deadline Crusher', description: 'Complete 3 tasks before their due date.', xpReward: 100, unlocked: false, icon: '🎯' }
]

const INITIAL_QUESTS = [
  { id: 'q_1', title: 'Complete 2 tasks today', period: 'daily', target: 2, progress: 0, xpReward: 25, completed: false },
  { id: 'q_2', title: 'Study for 25 minutes today', period: 'daily', target: 25, progress: 0, xpReward: 35, completed: false },
  { id: 'q_3', title: 'Complete 5 tasks this week', period: 'weekly', target: 5, progress: 0, xpReward: 20, completed: false }
]

function fromApiTask(task) {
  const status = String(task.status || '').trim().toLowerCase().replace(/_/g, ' ')
  return {
    id: task.id,
    title: task.title,
    subject: task.subject || task.category || 'General',
    subject_id: task.subject_id || null,
    priority: normalizeTaskPriority(task.priority),
    status: status === 'completed' || status === 'done'
      ? 'Done'
      : status === 'in progress'
        ? 'In progress'
        : 'To do',
    due: task.due_date || null,
    notes: task.notes || '',
    completedOn: status === 'completed' || status === 'done'
      ? String(task.completed_on || '').slice(0, 10) || undefined
      : undefined
  }
}

function toApiTaskStatus(status) {
  if (status === 'Done') return 'completed'
  if (status === 'In progress') return 'in_progress'
  return 'pending'
}

function updateTaskQuestProgress(data) {
  const today = todayISO()
  const date = new Date(`${today}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7))
  const weekStart = date.toISOString().slice(0, 10)
  const quests = (data.gamification?.quests || INITIAL_QUESTS).map((quest) => {
    if (quest.id !== 'q_1' && quest.id !== 'q_3') return quest
    const periodKey = quest.id === 'q_1' ? today : weekStart
    const progress = Math.min(
      Number(quest.target) || 0,
      (data.tasks || []).filter((task) => (
        task.status === 'Done' &&
        typeof task.completedOn === 'string' &&
        (quest.id === 'q_1'
          ? task.completedOn === today
          : task.completedOn >= weekStart && task.completedOn <= today)
      )).length
    )
    return {
      ...quest,
      period_key: periodKey,
      progress,
      completed: progress >= Number(quest.target)
    }
  })
  return {
    ...data,
    gamification: { ...data.gamification, quests }
  }
}

function defaultUserData() {
  return {
    profileImage: null,
    subjectAccentColor: DEFAULT_SUBJECT_ACCENT_COLOR,
    appAccentColor: null,
    tasks: [],
    events: [],
    messages: [],
    notifications: [],
    notificationSourceKeys: [],
    progressNotificationSnapshot: null,
    notificationPreferences: { ...DEFAULT_NOTIFICATION_PREFERENCES },
    gamification: {
      xp: 0,
      streak: 0,
      lastStudyDate: null,
      achievements: INITIAL_ACHIEVEMENTS,
      quests: INITIAL_QUESTS,
      subjectTime: {}
    }
  }
}

function getProgressNotificationSnapshot(progress) {
  const xp = Number(progress.xp) || 0
  return {
    xp,
    level: Math.floor(xp / 250) + 1,
    streak: Number(progress.streak) || 0,
    lastStudyDate: progress.lastStudyDate || null,
    achievements: Object.fromEntries(
      (Array.isArray(progress.achievements) ? progress.achievements : [])
        .filter((achievement) => achievement?.id)
        .map((achievement) => [achievement.id, Boolean(achievement.unlocked)])
    ),
    quests: Object.fromEntries(
      (Array.isArray(progress.quests) ? progress.quests : [])
        .filter((quest) => quest?.id)
        .map((quest) => [quest.id, {
          completed: Boolean(quest.completed),
          periodKey: quest.period_key || ''
        }])
    )
  }
}

function clearCachedGamification(data) {
  return Object.fromEntries(Object.entries(data || {}).map(([userId, userData]) => [
    userId,
    { ...userData, gamification: defaultUserData().gamification }
  ]))
}

function defaultState() {
  return {
    users: [],
    currentUserId: null,
    authToken: null,
    refreshToken: null,
    data: {},
    device: { connected: false, wakeWord: false, lastSync: null }
  }
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return defaultState()
    const parsed = JSON.parse(raw)
    if (!parsed.data || !parsed.authToken || !parsed.refreshToken || parsed.users?.some((user) => user.password)) return defaultState()
    const defaultGamification = defaultUserData().gamification
    parsed.data = Object.fromEntries(
      Object.entries(parsed.data).map(([userId, data]) => {
        const notifications = Array.isArray(data.notifications) ? data.notifications : []
        return [userId, {
          ...data,
          appAccentColor: isHexColor(data.appAccentColor)
            ? data.appAccentColor
            : isHexColor(data.subjectAccentColor) &&
                data.subjectAccentColor.toLowerCase() !== DEFAULT_SUBJECT_ACCENT_COLOR
              ? data.subjectAccentColor
              : null,
          notifications: limitNotificationsByType(notifications),
          notificationSourceKeys: [...new Set([
            ...(Array.isArray(data.notificationSourceKeys) ? data.notificationSourceKeys : []),
            ...(Array.isArray(data.dismissedNotificationKeys) ? data.dismissedNotificationKeys : []),
            ...notifications.map((item) => item?.sourceKey).filter(Boolean)
          ])],
          tasks: (data.tasks || []).filter((task) => !task.isSaving).map((task) => ({
            ...task,
            priority: normalizeTaskPriority(task.priority)
          })),
          messages: (data.messages || []).slice(-MAX_CACHED_MESSAGES),
          gamification: {
            ...defaultGamification,
            ...(data.gamification || {}),
            achievements: Array.isArray(data.gamification?.achievements)
              ? data.gamification.achievements
              : defaultGamification.achievements,
            quests: Array.isArray(data.gamification?.quests)
              ? data.gamification.quests
              : defaultGamification.quests,
            subjectTime: data.gamification?.subjectTime &&
              typeof data.gamification.subjectTime === 'object' &&
              !Array.isArray(data.gamification.subjectTime)
              ? data.gamification.subjectTime
              : defaultGamification.subjectTime
          }
        }]
      })
    )
    Object.values(parsed.data).forEach((data) => {
      delete data.gamification.subjects
      delete data.dismissedNotificationKeys
    })
    return parsed
  } catch (e) {
    console.warn('Kasarita: starting with default state.', e)
    return defaultState()
  }
}

function loadTheme() {
  try {
    return localStorage.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light'
  } catch (e) {
    console.warn('Kasarita: using the default light theme.', e)
    return 'light'
  }
}

function loadRoute() {
  try {
    const route = localStorage.getItem(ROUTE_STORAGE_KEY)
    return VALID_ROUTES.has(route) ? route : 'dashboard'
  } catch (error) {
    console.warn('Kasarita: using the dashboard because the last page could not be loaded.', error)
    return 'dashboard'
  }
}

export function AppProvider({ children }) {
  const [state, setState] = useState(loadState)
  const [theme, setTheme] = useState(loadTheme)
  const pushNotificationSnapshotRef = useRef({ userId: null, ids: new Set() })
  const progressNotificationSnapshotRef = useRef({ userId: null, snapshot: null })
  const [remindersByUser, setRemindersByUser] = useState({})
  const [remindersLoadErrorsByUser, setRemindersLoadErrorsByUser] = useState({})
  const [subjects, setSubjects] = useState([])
  const [studySessions, setStudySessions] = useState([])
  const [route, setRoute] = useState(loadRoute)
  const [modal, setModal] = useState({ type: null, payload: null })
  const [toast, setToast] = useState('')
  const toastTimer = useRef(null)
  const wsRef = useRef(null)
  const recentRealtimeEventsRef = useRef(new Map())
  const refreshPromiseRef = useRef(null)
  const progressReloadTimerRef = useRef(null)
  const pendingTaskTogglesRef = useRef(new Set())
  const pendingTaskToggleOriginalRef = useRef(new Map())
  const queuedTaskTogglesRef = useRef(new Map())
  const pendingTaskDeletesRef = useRef(new Set())
  const completingSessionsRef = useRef(new Set())
  const studySessionMutationRef = useRef(false)
  const studySessionQueueRef = useRef(Promise.resolve())
  const studySessionPendingCountRef = useRef(0)
  const studySessionStartsPendingRef = useRef(0)
  const pendingStudySessionIdsRef = useRef(new Map())
  const studySessionRevisionRef = useRef(0)
  const studySessionPollErrorRef = useRef(false)

  const refreshAccessToken = useCallback(async () => {
    if (!state.refreshToken) return null
    if (!refreshPromiseRef.current) {
      refreshPromiseRef.current = fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=refresh_token`, {
        method: 'POST',
        headers: { apikey: SUPABASE_ANON_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: state.refreshToken })
      })
        .then(async (response) => {
          const payload = await response.json()
          if (!response.ok || !payload.access_token) return null
          setState((s) => ({
            ...s,
            authToken: payload.access_token,
            refreshToken: payload.refresh_token || s.refreshToken
          }))
          return payload.access_token
        })
        .catch(() => null)
        .finally(() => {
          refreshPromiseRef.current = null
        })
    }
    return refreshPromiseRef.current
  }, [state.refreshToken])

  const authFetch = useCallback(async (url, options = {}) => {
    const request = (token) => {
      const headers = { ...(options.headers || {}) }
      if (token) headers.Authorization = `Bearer ${token}`
      return fetch(url, { ...options, headers })
    }

    let response = await request(state.authToken)
    if (response.status === 401 && state.refreshToken) {
      const accessToken = await refreshAccessToken()
      if (accessToken) response = await request(accessToken)
    }
    return response
  }, [refreshAccessToken, state.authToken, state.refreshToken])

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
    } catch (e) {
      console.warn('Kasarita: could not save state.', e)
    }
  }, [state])

  useEffect(() => () => clearTimeout(progressReloadTimerRef.current), [])

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme)
    } catch (e) {
      console.warn('Kasarita: could not save theme preference.', e)
    }
  }, [theme])

  useEffect(() => {
    try {
      localStorage.setItem(ROUTE_STORAGE_KEY, route)
    } catch (error) {
      console.warn('Kasarita: could not save the current page.', error)
    }
  }, [route])

  function showToast(msg) {
    setToast(msg)
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(''), 3000)
  }

  const currentUser = state.users.find((u) => u.id === state.currentUserId) || state.users[0] || null
  const userData = currentUser
    ? state.data[currentUser.id] || defaultUserData()
    : defaultUserData()
  const reminders = currentUser ? remindersByUser[currentUser.id] || [] : []
  const remindersLoadError = currentUser
    ? Boolean(remindersLoadErrorsByUser[currentUser.id])
    : false

  const currentUserRef = useRef(currentUser)
  useEffect(() => {
    currentUserRef.current = currentUser
  }, [currentUser])

  function updateRemindersForUser(userId, update) {
    if (!userId) return
    setRemindersByUser((current) => {
      const currentReminders = current[userId] || []
      const nextReminders = typeof update === 'function'
        ? update(currentReminders)
        : update
      return { ...current, [userId]: nextReminders }
    })
  }

  useEffect(() => {
    const root = document.documentElement
    const accentColor = isHexColor(userData.appAccentColor) ? userData.appAccentColor : null
    const accentProperties = [
      '--accent-violet',
      '--accent-indigo',
      '--accent-emerald',
      '--accent-amber',
      '--accent-cyan'
    ]
    const gradientProperties = ['--gradient-xp', '--gradient-study', '--gradient-streak']
    const properties = [...accentProperties, ...gradientProperties]

    if (!accentColor) {
      properties.forEach((property) => root.style.removeProperty(property))
      return
    }

    accentProperties.forEach((property) => root.style.setProperty(property, accentColor))
    gradientProperties.forEach((property) => {
      root.style.setProperty(property, `linear-gradient(135deg, ${accentColor}, ${accentColor})`)
    })
  }, [userData.appAccentColor])

  async function refreshConversationHistory(userId) {
    const response = await authFetch(
      `${API_BASE}/memory?session_id=${encodeURIComponent(userId)}&limit=${MAX_CACHED_MESSAGES}`
    )
    const payload = await response.json()
    if (!response.ok || !Array.isArray(payload.messages)) {
      throw new Error(payload.detail || `Conversation history load failed (HTTP ${response.status}).`)
    }

    const history = payload.messages
      .filter((message) => (
        ['user', 'assistant'].includes(message.role) &&
        typeof message.content === 'string' &&
        message.content.length > 0
      ))
      .map((message) => ({
        id: String(message.id || uid()),
        memoryId: String(message.id || ''),
        role: message.role,
        content: message.content,
        source: 'history',
        timestamp: message.created_at || new Date().toISOString()
      }))

    setState((currentState) => {
      const existing = currentState.data[userId] || defaultUserData()
      const localMessages = [...(existing.messages || [])]
      const matchedLocal = new Set()
      const messages = history.map((savedMessage) => {
        const matchIndex = localMessages.findIndex((localMessage, index) => (
          !matchedLocal.has(index) &&
          localMessage.role === savedMessage.role &&
          localMessage.content === savedMessage.content
        ))
        if (matchIndex < 0) return savedMessage
        matchedLocal.add(matchIndex)
        return { ...localMessages[matchIndex], memoryId: savedMessage.memoryId }
      })
      localMessages.forEach((message, index) => {
        if (!matchedLocal.has(index)) messages.push(message)
      })
      messages.sort((left, right) => (
        Date.parse(left.timestamp || 0) - Date.parse(right.timestamp || 0)
      ))
      return {
        ...currentState,
        data: {
          ...currentState.data,
          [userId]: { ...existing, messages: messages.slice(-MAX_CACHED_MESSAGES) }
        }
      }
    })
  }

  useEffect(() => {
    const userId = currentUser?.id
    if (!userId) return

    let active = true
    refreshConversationHistory(userId).catch((error) => {
      if (active) console.warn('Kasarita: could not load saved conversation history.', error)
    })

    return () => {
      active = false
    }
  }, [currentUser?.id, authFetch])

  function setProfileImage(profileImage) {
    const user = currentUserRef.current
    if (!user) return

    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: { ...currentData, profileImage }
        }
      }
    })
  }

  function setAppAccentColor(accentColor) {
    const user = currentUserRef.current
    if (!user || !isHexColor(accentColor)) return
    mutateUserData(user.id, (data) => ({
      ...data,
      subjectAccentColor: accentColor,
      appAccentColor: accentColor
    }))
  }

  async function updateProfileName(name) {
    const user = currentUserRef.current
    const fullName = String(name || '').trim()
    if (!user) throw new Error('Sign in before changing your name.')
    if (!fullName) throw new Error('Enter a name before saving.')
    if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
      throw new Error('Profile editing is not configured for this app.')
    }

    const response = await authFetch(`${SUPABASE_URL}/auth/v1/user`, {
      method: 'PUT',
      headers: {
        apikey: SUPABASE_ANON_KEY,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ data: { full_name: fullName } })
    })
    const payload = await response.json()
    if (!response.ok) {
      throw new Error(payload.msg || payload.message || 'Could not update your profile name.')
    }

    setState((currentState) => ({
      ...currentState,
      users: currentState.users.map((item) => (
        item.id === user.id ? { ...item, name: fullName } : item
      ))
    }))
    return fullName
  }

  const addNotification = useCallback((type, title, message, sourceKey = null) => {
    const user = currentUserRef.current
    if (!user) return

    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      const preferences = {
        ...DEFAULT_NOTIFICATION_PREFERENCES,
        ...(currentData.notificationPreferences || {})
      }
      if (!preferences.enabled || !preferences[type]) return s

      const notifications = currentData.notifications || []
      const sourceKeys = currentData.notificationSourceKeys || currentData.dismissedNotificationKeys || []
      if (sourceKey && (
        notifications.some((item) => item.sourceKey === sourceKey) ||
        sourceKeys.includes(sourceKey)
      )) return s

      const notification = {
        id: uid(),
        type,
        title,
        message,
        createdAt: new Date().toISOString(),
        read: false,
        sourceKey
      }
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notifications: limitNotificationsByType([notification, ...notifications]),
            notificationSourceKeys: sourceKey
              ? [...new Set([...sourceKeys, sourceKey])]
              : sourceKeys,
            notificationPreferences: preferences
          }
        }
      }
    })
  }, [])

  function setNotificationPreference(type, enabled) {
    const user = currentUserRef.current
    if (!user || !Object.prototype.hasOwnProperty.call(DEFAULT_NOTIFICATION_PREFERENCES, type)) return

    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notificationPreferences: {
              ...DEFAULT_NOTIFICATION_PREFERENCES,
              ...(currentData.notificationPreferences || {}),
              [type]: enabled
            }
          }
        }
      }
    })
  }

  function markNotificationRead(notificationId) {
    const user = currentUserRef.current
    if (!user) return
    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notifications: (currentData.notifications || []).map((item) =>
              item.id === notificationId ? { ...item, read: true } : item
            )
          }
        }
      }
    })
  }

  function markAllNotificationsRead() {
    const user = currentUserRef.current
    if (!user) return
    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notifications: (currentData.notifications || []).map((item) => ({ ...item, read: true }))
          }
        }
      }
    })
  }

  function deleteNotification(notificationId) {
    const user = currentUserRef.current
    if (!user) return
    setState((s) => {
      const currentData = s.data[user.id] || defaultUserData()
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notifications: (currentData.notifications || []).filter((item) => item.id !== notificationId),
            notificationSourceKeys: [
              ...(currentData.notificationSourceKeys || currentData.dismissedNotificationKeys || [])
            ]
          }
        }
      }
    })
  }

  // Calculate Level & Progress from XP
  const xp = userData.gamification?.xp || 0
  const level = Math.floor(xp / 250) + 1
  const currentLevelXp = xp % 250
  const xpToNextLevel = 250

  function mutateUserData(userId, fn) {
    setState((s) => {
      const existing = s.data[userId] || defaultUserData()
      const next = fn({
        profileImage: existing.profileImage || null,
        subjectAccentColor: existing.subjectAccentColor || DEFAULT_SUBJECT_ACCENT_COLOR,
        appAccentColor: existing.appAccentColor || null,
        tasks: [...(existing.tasks || [])],
        events: [...(existing.events || [])],
        messages: [...(existing.messages || [])],
        notifications: [...(existing.notifications || [])],
        notificationSourceKeys: [
          ...(existing.notificationSourceKeys || existing.dismissedNotificationKeys || [])
        ],
        progressNotificationSnapshot: existing.progressNotificationSnapshot || null,
        notificationPreferences: {
          ...DEFAULT_NOTIFICATION_PREFERENCES,
          ...(existing.notificationPreferences || {})
        },
        gamification: {
          ...existing.gamification,
          achievements: [...(existing.gamification?.achievements || INITIAL_ACHIEVEMENTS)],
          quests: [...(existing.gamification?.quests || INITIAL_QUESTS)],
          subjectTime: { ...(existing.gamification?.subjectTime || {}) }
        }
      })
      return { ...s, data: { ...s.data, [userId]: next } }
    })
  }

  async function reloadTasks() {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/tasks`)
      const payload = await response.json()
      if (!response.ok || !Array.isArray(payload.tasks)) {
        throw new Error(payload.detail || `Task load failed (HTTP ${response.status}).`)
      }
      mutateUserData(user.id, (d) => updateTaskQuestProgress({
        ...d,
        tasks: payload.tasks.map(fromApiTask)
      }))
    } catch (error) {
      console.warn('Kasarita: could not load tasks.', error)
    }
  }

  async function reloadSubjects() {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/subjects?include_archived=true`)
      const payload = await response.json()
      if (!response.ok || !Array.isArray(payload.subjects)) {
        throw new Error(payload.detail || 'Could not load subjects.')
      }
      setSubjects(payload.subjects)
    } catch (error) {
      console.warn('Kasarita: could not load subjects.', error)
      showToast(`Could not load subjects: ${error.message || 'Check the backend connection.'}`)
    }
  }

  async function reloadStudySessions() {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/study-sessions?limit=500`)
      const payload = await response.json()
      if (!response.ok || !Array.isArray(payload.sessions)) {
        throw new Error(payload.detail || 'Could not load study sessions.')
      }
      setStudySessions(payload.sessions)
      const totals = payload.sessions.reduce((result, session) => {
        const name = session.subject_name || 'Study'
        result[name] = (result[name] || 0) + Number(session.minutes || 0)
        return result
      }, {})
      setState((s) => {
        const currentData = s.data[user.id] || defaultUserData()
        return {
          ...s,
          data: {
            ...s.data,
            [user.id]: {
              ...currentData,
              gamification: { ...currentData.gamification, subjectTime: totals }
            }
          }
        }
      })
    } catch (error) {
      console.warn('Kasarita: could not load study sessions.', error)
      showToast(`Could not load study sessions: ${error.message || 'Check the backend connection.'}`)
    }
  }

  async function reloadOpenStudySession() {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/study-sessions/open`)
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Could not load the active study session.')
      const program = studyTimerState.pomodoroProgram
      if (
        payload.session?.pomodoro &&
        program?.userId === user.id &&
        program.phase === 'focus' &&
        program.currentSessionId !== payload.session.id
      ) {
        setPomodoroProgram({ ...program, currentSessionId: payload.session.id }, user.id)
      }
      setActiveStudySession(payload.session || null)
      setLastCompletedSession(null)
    } catch (error) {
      console.warn('Kasarita: could not load the active study session.', error)
      showToast(`Could not restore the study timer: ${error.message || 'Check the backend connection.'}`)
    }
  }

  async function reloadProgress() {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/progress`)
      const payload = await response.json()
      if (!response.ok || !payload.progress || typeof payload.progress !== 'object') {
        throw new Error(payload.detail || `Progress load failed (HTTP ${response.status}).`)
      }
      if (currentUserRef.current?.id !== user.id) return
      const snapshot = getProgressNotificationSnapshot(payload.progress)
      const previous = progressNotificationSnapshotRef.current.userId === user.id
        ? progressNotificationSnapshotRef.current
        : {
            userId: user.id,
            snapshot: state.data[user.id]?.progressNotificationSnapshot || null
          }
      if (previous.userId === user.id && previous.snapshot) {
        const oldSnapshot = previous.snapshot
        for (const achievement of payload.progress.achievements || []) {
          if (achievement?.unlocked && !oldSnapshot.achievements[achievement.id]) {
            addNotification(
              'reward',
              'Achievement unlocked',
              `${achievement.name} · +${achievement.xpReward || 0} XP`,
              `achievement:${achievement.id}`
            )
          }
        }
        for (const quest of payload.progress.quests || []) {
          const oldQuest = oldSnapshot.quests[quest?.id]
          const periodKey = quest?.period_key || ''
          if (
            quest?.completed &&
            (!oldQuest?.completed || oldQuest.periodKey !== periodKey)
          ) {
            addNotification(
              'reward',
              'Quest completed',
              `${quest.title || 'Quest'} · +${quest.xpReward || 0} XP`,
              `quest:${quest.id}:${periodKey || 'completed'}`
            )
          }
        }
        if (snapshot.streak > oldSnapshot.streak) {
          addNotification(
            'reward',
            'Study streak extended',
            `Your streak is now ${snapshot.streak} day${snapshot.streak === 1 ? '' : 's'}.`,
            `streak:${snapshot.lastStudyDate || todayISO()}:${snapshot.streak}`
          )
        }
        if (snapshot.level > oldSnapshot.level) {
          addNotification(
            'reward',
            'Level up!',
            `You reached level ${snapshot.level}.`,
            `level:${snapshot.level}`
          )
        }
      }
      progressNotificationSnapshotRef.current = { userId: user.id, snapshot }
      setState((s) => {
        const currentData = s.data[user.id] || defaultUserData()
        return {
          ...s,
          data: {
            ...s.data,
            [user.id]: {
              ...currentData,
              gamification: {
                ...defaultUserData().gamification,
                ...payload.progress,
                subjectTime: currentData.gamification?.subjectTime || {}
              },
              progressNotificationSnapshot: snapshot
            }
          }
        }
      })
    } catch (error) {
      console.warn('Kasarita: could not load study progress.', error)
      showToast(`Could not load XP and study progress: ${error.message || 'Check the backend connection.'}`)
    }
  }

  function scheduleProgressReload() {
    clearTimeout(progressReloadTimerRef.current)
    progressReloadTimerRef.current = setTimeout(() => {
      progressReloadTimerRef.current = null
      void reloadProgress()
    }, 750)
  }

  function reloadReminders(userId = currentUserRef.current?.id) {
    if (!userId) return
    authFetch(`${API_BASE}/reminders`)
      .then((res) => {
        if (!res.ok) throw new Error(`Reminder request failed with status ${res.status}`)
        return res.json()
      })
      .then(({ reminders: savedReminders }) => {
        if (!Array.isArray(savedReminders)) {
          throw new Error('Reminder response did not contain a reminders list')
        }
        updateRemindersForUser(userId, savedReminders)
        setRemindersLoadErrorsByUser((current) => ({ ...current, [userId]: false }))
      })
      .catch((error) => {
        console.warn('Kasarita: could not load reminders.', error)
        setRemindersLoadErrorsByUser((current) => ({ ...current, [userId]: true }))
      })
  }

  async function markReminderDone(reminderId) {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/reminders/${reminderId}`, { method: 'PATCH' })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.error || `Reminder update failed with status ${response.status}`)
      }
      updateRemindersForUser(user.id, (items) => items.map((item) =>
        item.id === reminderId ? payload.reminder : item
      ))
      showToast('Reminder marked as done.')
    } catch (error) {
      console.warn('Kasarita: could not complete reminder.', error)
      showToast('Could not mark reminder as done. Please try again.')
    }
  }

  async function updateReminder(reminderId, { title, date, time }) {
    const user = currentUserRef.current
    if (!user) throw new Error('Sign in before updating a reminder.')
    const remindAt = time ? `${date}T${time}:00` : date
    const response = await authFetch(`${API_BASE}/reminders/${reminderId}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: title.trim(), remind_at: remindAt })
    })
    const payload = await response.json()
    if (!response.ok || payload.status !== 'ok' || !payload.reminder) {
      throw new Error(payload.detail || payload.error || `Reminder update failed with status ${response.status}`)
    }

    updateRemindersForUser(user.id, (items) => items.map((item) =>
      item.id === reminderId ? payload.reminder : item
    ))
    mutateUserData(user.id, (data) => ({
      ...data,
      events: data.events.map((event) => (
        event.reminderId === reminderId
          ? { ...event, title: title.trim(), date, time }
          : event
      ))
    }))
    showToast('Reminder updated.')
  }

  async function deleteReminder(reminderId) {
    const user = currentUserRef.current
    if (!user) return
    try {
      const response = await authFetch(`${API_BASE}/reminders/${reminderId}`, { method: 'DELETE' })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.error || `Reminder deletion failed with status ${response.status}`)
      }
      updateRemindersForUser(user.id, (items) => items.filter((item) => item.id !== reminderId))
      mutateUserData(user.id, (data) => ({
        ...data,
        events: data.events.filter((event) => event.reminderId !== reminderId)
      }))
      showToast('Reminder deleted.')
    } catch (error) {
      console.warn('Kasarita: could not delete reminder.', error)
      showToast('Could not delete reminder. Please try again.')
    }
  }

  useEffect(() => {
    if (!currentUser) return

    function checkDueNotifications() {
      const today = todayISO()
      const now = Date.now()
      ;(userData.tasks || []).forEach((task) => {
        if (task.status === 'Done' || !task.due || task.due > today) return
        addNotification(
          'task',
          task.due < today ? 'Task overdue' : 'Task due today',
          `${task.title} · ${normalizeTaskPriority(task.priority)} priority`,
          `task-due:${task.id}:${task.due}`
        )
      })

      reminders.forEach((reminder) => {
        if (reminder.status === 'completed' || !reminder.remind_at) return
        const isDateOnly = /^\d{4}-\d{2}-\d{2}$/.test(reminder.remind_at)
        const remindAt = isDateOnly ? null : Date.parse(reminder.remind_at)
        const isDue = isDateOnly
          ? reminder.remind_at <= today
          : Number.isFinite(remindAt) && remindAt <= now
        if (!isDue) return
        addNotification(
          'reminder',
          'Reminder due',
          reminder.title,
          `reminder-due:${reminder.id}:${reminder.remind_at}`
        )
      })
    }

    checkDueNotifications()
    const interval = setInterval(checkDueNotifications, 60 * 1000)
    return () => clearInterval(interval)
  }, [currentUser?.id, userData.tasks, reminders, addNotification])

  useEffect(() => {
    const snapshot = pushNotificationSnapshotRef.current
    const currentNotifications = userData.notifications || []
    if (!currentUser) {
      pushNotificationSnapshotRef.current = { userId: null, ids: new Set() }
      return
    }

    const currentIds = new Set(currentNotifications.map((notification) => notification.id))
    if (snapshot.userId !== currentUser.id) {
      pushNotificationSnapshotRef.current = { userId: currentUser.id, ids: currentIds }
      return
    }
    const addedNotifications = currentNotifications.filter((notification) => !snapshot.ids.has(notification.id))
    pushNotificationSnapshotRef.current = { userId: currentUser.id, ids: currentIds }

    addedNotifications.forEach((notification) => {
      if (notification.type === 'task' || notification.type === 'reminder') return
      void (async () => {
        try {
          const response = await authFetch(`${API_BASE}/notifications/push`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              type: notification.type,
              title: notification.title,
              message: notification.message,
              source_key: notification.sourceKey || notification.id
            })
          })
          if (!response.ok) {
            const payload = await response.json()
            throw new Error(payload.detail || `Push request failed with status ${response.status}.`)
          }
        } catch (error) {
          console.warn('Kasarita: could not deliver a push notification.', error)
        }
      })()
    })
  }, [authFetch, currentUser?.id, userData.notifications])

  useEffect(() => {
    if (!currentUser) {
      setSubjects([])
      setStudySessions([])
      setActiveStudySession(null)
      setLastCompletedSession(null)
      updateStudyTimerState({ pomodoroProgram: null })
      setStudySessionStarting(false)
      return
    }
    setSubjects([])
    setStudySessions([])
    setActiveStudySession(null)
    setLastCompletedSession(null)
    updateStudyTimerState({ pomodoroProgram: readPomodoroProgram(currentUser.id) })
    setStudySessionStarting(false)
    reloadReminders(currentUser.id)
    reloadProgress()
    reloadSubjects().then(() => reloadTasks())
    reloadStudySessions()
    reloadOpenStudySession()
  }, [currentUser?.id])

  useEffect(() => {
    const userId = currentUser?.id
    if (!userId) return
    let active = true
    let requestPending = false

    async function synchronizeOpenStudySession() {
      if (requestPending || studySessionMutationRef.current) return
      requestPending = true
      const revision = studySessionRevisionRef.current
      try {
        const response = await authFetch(`${API_BASE}/study-sessions/open`)
        const payload = await response.json()
        if (!response.ok || !Object.prototype.hasOwnProperty.call(payload, 'session')) {
          throw new Error(payload.detail || 'Could not synchronize the study timer.')
        }
        if (
          !active ||
          currentUserRef.current?.id !== userId ||
          studySessionMutationRef.current ||
          studySessionRevisionRef.current !== revision
        ) return

        studySessionPollErrorRef.current = false
        const remoteSession = payload.session || null
        const currentSession = studyTimerState.activeStudySession
        const program = studyTimerState.pomodoroProgram
        if (
          remoteSession?.pomodoro &&
          program?.userId === userId &&
          program.phase === 'focus' &&
          program.currentSessionId !== remoteSession.id
        ) {
          setPomodoroProgram({ ...program, currentSessionId: remoteSession.id }, userId)
        }
        const endedRemotely = Boolean(currentSession && !remoteSession)
        const changedSession = Boolean(
          remoteSession && currentSession?.id !== remoteSession.id
        )
        if (endedRemotely || changedSession) setLastCompletedSession(null)
        setActiveStudySession((existing) => {
          if (!existing && !remoteSession) return existing
          if (
            existing?.id === remoteSession?.id &&
            existing?.paused_at === remoteSession?.paused_at &&
            Number(existing?.paused_seconds || 0) === Number(remoteSession?.paused_seconds || 0) &&
            existing?.started_at === remoteSession?.started_at
          ) return existing
          return remoteSession
        })
        if (endedRemotely) {
          await Promise.all([reloadStudySessions(), reloadProgress()])
        }
      } catch (error) {
        if (active && !studySessionPollErrorRef.current) {
          studySessionPollErrorRef.current = true
          console.warn('Kasarita: could not synchronize the study timer.', error)
        }
      } finally {
        requestPending = false
      }
    }

    const interval = setInterval(synchronizeOpenStudySession, 10000)
    document.addEventListener('visibilitychange', synchronizeOpenStudySession)
    return () => {
      active = false
      clearInterval(interval)
      document.removeEventListener('visibilitychange', synchronizeOpenStudySession)
    }
  }, [currentUser?.id, authFetch])

  const lastMsgRef = useRef({ role: '', content: '', time: 0 })

  function addMessage(role, content, source = 'web') {
    const user = currentUserRef.current
    if (!user || !content) return null

    // Dedup guard: reject identical role+content within 2 seconds
    const now = Date.now()
    const last = lastMsgRef.current
    if (last.role === role && last.content === content && now - last.time < 2000) {
      return null
    }
    lastMsgRef.current = { role, content, time: now }

    const msg = {
      id: uid(),
      role,
      content,
      source,
      timestamp: new Date().toISOString()
    }
    mutateUserData(user.id, (d) => {
      d.messages = [...(d.messages || []), msg].slice(-MAX_CACHED_MESSAGES)
      return d
    })
    return msg
  }

  // Real-time WebSocket connection to backend
  useEffect(() => {
    let reconnectTimer = null
    let mounted = true

    function connect() {
      if (!mounted) return
      try {
        const ws = new WebSocket(WS_BASE)
        wsRef.current = ws

        ws.onmessage = (event) => {
          try {
            const payload = JSON.parse(event.data)
            const source = payload.source || 'esp32'
            const eventId = payload.event_id
            if (source === 'esp32' && typeof eventId === 'string') {
              const now = Date.now()
              for (const [id, receivedAt] of recentRealtimeEventsRef.current) {
                if (now - receivedAt > 60000) recentRealtimeEventsRef.current.delete(id)
              }
              if (recentRealtimeEventsRef.current.has(eventId)) return
              recentRealtimeEventsRef.current.set(eventId, now)
            }

            // Record transcript as user msg + reply as assistant msg
            if (payload.transcript) {
              addMessage('user', payload.transcript, source)
            }
            if (payload.reply) {
              addMessage('assistant', payload.reply, source)
            }

            if (source === 'esp32') {
              showToast('🎙️ Voice activity received from ESP32!')
            }

            // If task command executed on ESP32 or backend, refresh task list
            if (payload.tool || payload.status === 'action_completed') {
              reloadTasks()
              reloadReminders()
            }
          } catch (err) {
            console.warn('WebSocket message parse error:', err)
          }
        }

        ws.onclose = () => {
          wsRef.current = null
          if (mounted) {
            reconnectTimer = setTimeout(connect, 3000)
          }
        }

        ws.onerror = () => {
          ws.close()
        }
      } catch (err) {
        console.warn('WebSocket connection not available.')
        if (mounted) {
          reconnectTimer = setTimeout(connect, 5000)
        }
      }
    }

    connect()

    return () => {
      mounted = false
      clearTimeout(reconnectTimer)
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
        wsRef.current = null
      }
    }
  }, [])


  function enqueueStudySessionOperation(operation) {
    studySessionPendingCountRef.current += 1
    studySessionMutationRef.current = true
    studySessionRevisionRef.current += 1
    const operationPromise = studySessionQueueRef.current
      .catch(() => undefined)
      .then(operation)
    studySessionQueueRef.current = operationPromise.catch(() => undefined)
    return operationPromise.finally(() => {
      studySessionPendingCountRef.current -= 1
      studySessionMutationRef.current = studySessionPendingCountRef.current > 0
      studySessionRevisionRef.current += 1
    })
  }

  function getPersistedStudySessionId(sessionId) {
    if (!sessionId) return null
    if (pendingStudySessionIdsRef.current.has(sessionId)) {
      return pendingStudySessionIdsRef.current.get(sessionId)
    }
    return sessionId.startsWith('pending-') ? null : sessionId
  }

  function forgetPendingStudySessionId(persistedId) {
    for (const [pendingId, sessionId] of pendingStudySessionIdsRef.current) {
      if (sessionId === persistedId) pendingStudySessionIdsRef.current.delete(pendingId)
    }
  }

  function isCurrentStudySessionIntent(sessionId, persistedId, intendedSession) {
    const currentSession = studyTimerState.activeStudySession
    return (
      (currentSession?.id === sessionId || currentSession?.id === persistedId) &&
      currentSession.paused_at === intendedSession.paused_at &&
      Number(currentSession.paused_seconds || 0) === Number(intendedSession.paused_seconds || 0)
    )
  }

  async function startStudySession(
    subjectId,
    minutes = 25,
    taskId = null,
    pomodoro = false,
    pomodoroProgramId = null
  ) {
    const user = currentUserRef.current
    const activeStudySession = studyTimerState.activeStudySession
    const currentProgram = studyTimerState.pomodoroProgram
    const currentBlock = currentProgram?.phase === 'focus'
      ? currentProgram.blocks[currentProgram.currentIndex]
      : null
    const isSequenceFocus = Boolean(
      pomodoroProgramId &&
      currentProgram?.id === pomodoroProgramId &&
      currentBlock &&
      currentProgram.subjectId === subjectId &&
      Number(currentBlock.focusMinutes) === Number(minutes)
    )
    if (!user) return false
    if (activeStudySession || (currentProgram && !isSequenceFocus)) {
      showToast(currentProgram
        ? 'Finish or cancel the current Pomodoro sequence before starting another timer.'
        : 'Finish or cancel the current timer before starting another session.')
      return false
    }
    const subject = subjects.find((item) => item.id === subjectId && !item.archived_at)
    if (!subject) {
      showToast('Choose an active subject before starting a session.')
      return false
    }
    const startedAt = new Date().toISOString()
    const pendingSessionId = `pending-${Date.now()}`
    setActiveStudySession({
      id: pendingSessionId,
      user_id: user.id,
      subject_id: subjectId,
      subject_name: subject.name,
      started_at: startedAt,
      ended_at: null,
      duration_minutes: minutes,
      pomodoro,
      paused_at: null,
      paused_seconds: 0,
      minutes: null,
      task_id: taskId,
      source: 'web'
    })
    setLastCompletedSession(null)
    studySessionStartsPendingRef.current += 1
    setStudySessionStarting(true)
    return enqueueStudySessionOperation(async () => {
      try {
        const response = await authFetch(`${API_BASE}/study-sessions`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            subject_id: subjectId,
            duration_minutes: minutes,
            task_id: taskId,
            pomodoro
          })
        })
        const payload = await response.json()
        if (!response.ok || !payload.session) {
          throw new Error(payload.detail || `Could not start session (HTTP ${response.status}).`)
        }
        pendingStudySessionIdsRef.current.set(pendingSessionId, payload.session.id)
        if (currentUserRef.current?.id === user.id) {
          setActiveStudySession((currentSession) => {
            if (currentSession?.id !== pendingSessionId) return currentSession
            return {
              ...payload.session,
              paused_at: currentSession.paused_at,
              paused_seconds: currentSession.paused_seconds
            }
          })
          if (studyTimerState.activeStudySession?.id === pendingSessionId) {
            showToast(`Started ${minutes}-minute ${pomodoro ? 'Pomodoro' : 'focus'} session for ${subject.name}.`)
          }
        }
        return true
      } catch (error) {
        console.warn('Kasarita: could not start study session.', error)
        if (
          currentUserRef.current?.id === user.id &&
          studyTimerState.activeStudySession?.id === pendingSessionId
        ) {
          setActiveStudySession(null)
          if (error.message?.includes('open study session')) void reloadOpenStudySession()
        }
        if (studyTimerState.lastCompletedSession?.id === pendingSessionId) {
          setLastCompletedSession(null)
        }
        showToast(`Could not start the study session: ${error.message || 'Check the backend connection.'}`)
        return false
      } finally {
        studySessionStartsPendingRef.current = Math.max(0, studySessionStartsPendingRef.current - 1)
        setStudySessionStarting(studySessionStartsPendingRef.current > 0)
      }
    })
  }

  async function startPomodoroFocus(program) {
    if (studyTimerState.pomodoroProgram?.id !== program.id) return false
    const block = program.blocks[program.currentIndex]
    if (!block) {
      setPomodoroProgram(null, program.userId)
      return false
    }

    const focusProgram = {
      ...program,
      phase: 'focus',
      currentSessionId: null,
      breakStartedAt: null,
      breakPausedAt: null,
      breakPausedSeconds: 0
    }
    setPomodoroProgram(focusProgram, program.userId)
    const started = await startStudySession(
      program.subjectId,
      block.focusMinutes,
      null,
      true,
      program.id
    )
    if (!started) {
      if (studyTimerState.pomodoroProgram?.id === program.id) {
        setPomodoroProgram(null, program.userId)
      }
      return false
    }

    if (studyTimerState.pomodoroProgram?.id === program.id) {
      setPomodoroProgram({
        ...studyTimerState.pomodoroProgram,
        currentSessionId: studyTimerState.activeStudySession?.id || null
      }, program.userId)
    }
    return true
  }

  async function startPomodoroProgram(subjectId, blocks) {
    const user = currentUserRef.current
    const validationError = validatePomodoroBlocks(blocks)
    if (validationError) {
      showToast(validationError)
      return false
    }
    if (!user) return false
    if (studyTimerState.activeStudySession || studyTimerState.pomodoroProgram) {
      showToast(studyTimerState.pomodoroProgram
        ? 'Finish or cancel the current Pomodoro sequence before starting another timer.'
        : 'Finish or cancel the current timer before starting a Pomodoro sequence.')
      return false
    }
    if (!subjects.some((subject) => subject.id === subjectId && !subject.archived_at)) {
      showToast('Choose an active subject before starting a Pomodoro sequence.')
      return false
    }

    const program = {
      id: uid(),
      userId: user.id,
      subjectId,
      blocks: blocks.map((block) => ({
        name: block.name.trim(),
        focusMinutes: Number(block.focusMinutes),
        breakMinutes: Number(block.breakMinutes)
      })),
      currentIndex: 0,
      phase: 'focus',
      currentSessionId: null,
      breakStartedAt: null,
      breakPausedAt: null,
      breakPausedSeconds: 0
    }
    setPomodoroProgram(program, user.id)
    return startPomodoroFocus(program)
  }

  async function advancePomodoroBreak(programId, skipped = false) {
    const program = studyTimerState.pomodoroProgram
    if (program?.id !== programId || program.phase !== 'break') return false
    const nextProgram = completePomodoroBreak(program)
    if (!nextProgram) {
      setPomodoroProgram(null, program.userId)
      return false
    }

    const nextBlock = nextProgram.blocks[nextProgram.currentIndex]
    const started = await startPomodoroFocus(nextProgram)
    addNotification(
      'study',
      started
        ? skipped ? 'Break skipped' : 'Break complete'
        : 'Pomodoro could not continue',
      started
        ? `Time for Pomodoro ${nextProgram.currentIndex + 1}: ${nextBlock.name}.`
        : `Could not start Pomodoro ${nextProgram.currentIndex + 1}: ${nextBlock.name}.`,
      `pomodoro:${program.id}:break:${program.currentIndex}`
    )
    return started
  }

  function pausePomodoroBreak() {
    const program = studyTimerState.pomodoroProgram
    if (program?.phase !== 'break' || program.breakPausedAt) return false
    setPomodoroProgram({
      ...program,
      breakPausedAt: new Date().toISOString()
    }, program.userId)
    return true
  }

  function resumePomodoroBreak() {
    const program = studyTimerState.pomodoroProgram
    if (program?.phase !== 'break' || !program.breakPausedAt) return false
    const pausedSeconds = Math.max(
      0,
      Math.floor((Date.now() - Date.parse(program.breakPausedAt)) / 1000)
    )
    setPomodoroProgram({
      ...program,
      breakPausedAt: null,
      breakPausedSeconds: Number(program.breakPausedSeconds || 0) + pausedSeconds
    }, program.userId)
    return true
  }

  async function cancelPomodoroProgram() {
    const program = studyTimerState.pomodoroProgram
    if (!program) return false
    if (program.phase === 'focus' && studyTimerState.activeStudySession) {
      const cancelled = await cancelStudySession()
      if (cancelled && studyTimerState.pomodoroProgram?.id === program.id) {
        setPomodoroProgram(null, program.userId)
      }
      return cancelled
    }
    setPomodoroProgram(null, program.userId)
    showToast('Pomodoro sequence cancelled.')
    return true
  }

  function updateStudySession(action) {
    const activeStudySession = studyTimerState.activeStudySession
    const sessionId = activeStudySession?.id
    const previousSession = activeStudySession
    if (!sessionId || !previousSession) return false
    if (action === 'pause' && previousSession.paused_at) return false
    if (action === 'resume' && !previousSession.paused_at) return false
    const now = new Date()
    const optimisticSession = action === 'pause'
      ? { ...previousSession, paused_at: now.toISOString() }
      : {
          ...previousSession,
          paused_at: null,
          paused_seconds: Number(previousSession.paused_seconds || 0) +
            Math.max(0, Math.floor((now.getTime() - Date.parse(previousSession.paused_at)) / 1000))
        }
    setActiveStudySession(optimisticSession)
    return enqueueStudySessionOperation(async () => {
      const persistedId = getPersistedStudySessionId(sessionId)
      if (!persistedId) return false
      try {
        const response = await authFetch(`${API_BASE}/study-sessions/${persistedId}/${action}`, {
          method: 'POST'
        })
        const payload = await response.json()
        if (!response.ok || !payload.session) {
          throw new Error(payload.detail || `Could not ${action} the study session.`)
        }
        if (isCurrentStudySessionIntent(sessionId, persistedId, optimisticSession)) {
          setActiveStudySession(payload.session)
        }
        return true
      } catch (error) {
        console.warn(`Kasarita: could not ${action} study session.`, error)
        if (isCurrentStudySessionIntent(sessionId, persistedId, optimisticSession)) {
          setActiveStudySession((currentSession) => ({
            ...currentSession,
            paused_at: previousSession.paused_at,
            paused_seconds: previousSession.paused_seconds
          }))
        }
        showToast(`Could not ${action} the study session: ${error.message || 'Try again.'}`)
        if (studySessionPendingCountRef.current === 1) void reloadOpenStudySession()
        return false
      }
    })
  }

  function pauseStudySession() {
    return updateStudySession('pause')
  }

  function resumeStudySession() {
    return updateStudySession('resume')
  }

  function stopStudySession(
    sessionId = studyTimerState.activeStudySession?.id
  ) {
    const previousSession = studyTimerState.activeStudySession
    if (
      !sessionId ||
      !previousSession ||
      previousSession.id !== sessionId ||
      completingSessionsRef.current.has(sessionId)
    ) return false
    const now = new Date()
    const stoppedAt = previousSession.paused_at
      ? Date.parse(previousSession.paused_at)
      : now.getTime()
    const elapsedSeconds = Math.max(
      0,
      Math.floor((stoppedAt - Date.parse(previousSession.started_at)) / 1000) -
        Number(previousSession.paused_seconds || 0)
    )
    const currentProgram = studyTimerState.pomodoroProgram
    const programBlock = getPomodoroFocusBlock(currentProgram, previousSession)
    const completedFocus = isPomodoroFocusComplete(
      programBlock,
      elapsedSeconds
    )
    const completedSession = {
      ...previousSession,
      ended_at: now.toISOString(),
      minutes: Math.ceil(Math.min(
        elapsedSeconds,
        Number(previousSession.duration_minutes || 25) * 60
      ) / 60)
    }
    completingSessionsRef.current.add(sessionId)
    setActiveStudySession(null)
    setLastCompletedSession(completedSession)
    return enqueueStudySessionOperation(async () => {
      const persistedId = getPersistedStudySessionId(sessionId)
      if (!persistedId) {
        completingSessionsRef.current.delete(sessionId)
        return false
      }
      try {
        const response = await authFetch(`${API_BASE}/study-sessions/${persistedId}/stop`, {
          method: 'POST'
        })
        const payload = await response.json()
        if (!response.ok || !payload.session) {
          throw new Error(payload.detail || `Could not stop the study session (HTTP ${response.status}).`)
        }
        forgetPendingStudySessionId(persistedId)
        if (studyTimerState.lastCompletedSession?.id === sessionId) {
          setLastCompletedSession(payload.session)
        }
        completeStudySession(
          payload.session.subject_name,
          payload.session.minutes,
          persistedId,
          Boolean(payload.session.pomodoro) && (!programBlock || completedFocus),
          completedFocus
            ? {
                programId: currentProgram.id,
                index: currentProgram.currentIndex,
                count: currentProgram.blocks.length,
                block: programBlock
              }
            : null
        )
        if (programBlock && currentProgram) {
          if (!completedFocus) {
            setPomodoroProgram(null, currentProgram.userId)
          } else {
            const nextProgram = completePomodoroFocus(currentProgram)
            if (!nextProgram) {
              setPomodoroProgram(null, currentProgram.userId)
            } else if (nextProgram.phase === 'break') {
              setPomodoroProgram(nextProgram, currentProgram.userId)
            } else {
              void startPomodoroFocus(nextProgram)
            }
          }
        }
        void Promise.all([reloadStudySessions(), reloadProgress()])
        return true
      } catch (error) {
        console.warn('Kasarita: could not stop study session.', error)
        if (
          !studyTimerState.activeStudySession &&
          studyTimerState.lastCompletedSession?.id === sessionId
        ) {
          setActiveStudySession({ ...previousSession, id: persistedId })
          setLastCompletedSession(null)
        }
        showToast(`Could not stop the study session: ${error.message || 'Try again.'}`)
        if (!studyTimerState.activeStudySession) void reloadOpenStudySession()
        return false
      } finally {
        completingSessionsRef.current.delete(sessionId)
      }
    })
  }

  function cancelStudySession() {
    const activeStudySession = studyTimerState.activeStudySession
    const sessionId = activeStudySession?.id
    if (!sessionId) return false
    setActiveStudySession(null)
    setLastCompletedSession(null)
    return enqueueStudySessionOperation(async () => {
      const persistedId = getPersistedStudySessionId(sessionId)
      if (!persistedId) return false
      try {
        const response = await authFetch(`${API_BASE}/study-sessions/${persistedId}`, {
          method: 'DELETE'
        })
        const payload = await response.json()
        if (!response.ok || payload.status !== 'ok') {
          throw new Error(payload.detail || 'Could not cancel the study session.')
        }
        forgetPendingStudySessionId(persistedId)
        const program = studyTimerState.pomodoroProgram
        if (getPomodoroFocusBlock(program, activeStudySession)) {
          setPomodoroProgram(null, program.userId)
        }
        showToast('Study session cancelled.')
        return true
      } catch (error) {
        console.warn('Kasarita: could not cancel study session.', error)
        if (!studyTimerState.activeStudySession && !studyTimerState.lastCompletedSession) {
          setActiveStudySession({ ...activeStudySession, id: persistedId })
        }
        showToast(`Could not cancel the study session: ${error.message || 'Try again.'}`)
        if (!studyTimerState.activeStudySession) void reloadOpenStudySession()
        return false
      }
    })
  }

  function completeStudySession(subject, minutes, sessionId, pomodoro = false, programDetails = null) {
    if (!currentUser) return
    const { programId, index, count, block } = programDetails || {}
    const isFinalPomodoro = programDetails && index === count - 1
    const nextBlock = programDetails ? programDetails.index < count - 1
      ? studyTimerState.pomodoroProgram?.blocks[index + 1]
      : null
      : null
    const notificationTitle = programDetails
      ? `Pomodoro ${index + 1} complete`
      : pomodoro ? 'Pomodoro complete' : 'Study session complete'
    let notificationMessage = `${subject} · ${minutes} minutes`
    if (programDetails) {
      notificationMessage = isFinalPomodoro
        ? `${block.name} is done. You finished all ${count} Pomodoros.`
        : block.breakMinutes > 0
          ? `${block.name} is done. Time for a ${block.breakMinutes}-minute break.`
          : `${block.name} is done. Starting Pomodoro ${index + 2}: ${nextBlock.name}.`
    }
    addNotification(
      'study',
      notificationTitle,
      notificationMessage,
      programDetails
        ? `pomodoro:${programId}:focus:${index}`
        : sessionId ? `study-session-complete:${sessionId}` : null
    )
    addMessage(
      'assistant',
      programDetails
        ? `${block.name} is complete${isFinalPomodoro ? '. Your Pomodoro sequence is finished.' : '.'}`
        : `Awesome job! You completed a ${minutes}-minute ${pomodoro ? 'Pomodoro' : 'study'} session for ${subject}.`,
      'web'
    )
  }

  async function addSubject(name) {
    try {
      const response = await authFetch(`${API_BASE}/subjects`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name })
      })
      const payload = await response.json()
      if (!response.ok || !payload.subject) {
        throw new Error(payload.detail || `Subject creation failed (HTTP ${response.status}).`)
      }
      setSubjects((items) => [...items, payload.subject].sort((a, b) => a.name.localeCompare(b.name)))
      return true
    } catch (error) {
      showToast(`Could not add subject: ${error.message || 'Try again.'}`)
      return false
    }
  }

  async function renameSubject(subjectId, name) {
    try {
      const response = await authFetch(`${API_BASE}/subjects/${subjectId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name })
      })
      const payload = await response.json()
      if (!response.ok || !payload.subject) {
        throw new Error(payload.detail || `Subject rename failed (HTTP ${response.status}).`)
      }
      setSubjects((items) => items.map((item) => item.id === subjectId ? payload.subject : item))
      await reloadTasks()
      await reloadStudySessions()
      return true
    } catch (error) {
      showToast(`Could not rename subject: ${error.message || 'Try again.'}`)
      return false
    }
  }

  async function archiveSubject(subjectId) {
    try {
      const response = await authFetch(`${API_BASE}/subjects/${subjectId}/archive`, { method: 'POST' })
      const payload = await response.json()
      if (!response.ok || !payload.subject) {
        throw new Error(payload.detail || `Subject archive failed (HTTP ${response.status}).`)
      }
      setSubjects((items) => items.map((item) => item.id === subjectId ? payload.subject : item))
      showToast(`${payload.subject.name} archived. Existing tasks and study history remain.`)
      return true
    } catch (error) {
      showToast(`Could not archive subject: ${error.message || 'Try again.'}`)
      return false
    }
  }

  async function addTask(task) {
    const user = currentUserRef.current
    if (!user) return false
    const localId = uid()
    const normalizedTask = {
      ...task,
      title: cap(task.title.trim()),
      priority: normalizeTaskPriority(task.priority)
    }
    mutateUserData(currentUser.id, (d) => {
      d.tasks = [{
        id: localId,
        subject_id: normalizedTask.subject_id || null,
        completedOn: normalizedTask.status === 'Done' ? todayISO() : undefined,
        ...normalizedTask,
        isSaving: true
      }, ...d.tasks]
      return updateTaskQuestProgress(d)
    })
    try {
      const response = await authFetch(`${API_BASE}/tasks`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          arguments: {
            title: normalizedTask.title,
            subject: normalizedTask.subject || normalizedTask.category || 'General',
            subject_id: normalizedTask.subject_id || null,
            notes: normalizedTask.notes || '',
            due_date: normalizedTask.due || null,
            priority: (normalizedTask.priority || 'Medium').toLowerCase(),
            status: toApiTaskStatus(normalizedTask.status)
          }
        })
      })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok' || !payload.task) {
        throw new Error(payload.error || payload.detail || `Task save failed (HTTP ${response.status}).`)
      }
      mutateUserData(user.id, (d) => updateTaskQuestProgress({
        ...d,
        tasks: [fromApiTask(payload.task), ...d.tasks.filter((item) => item.id !== localId)]
      }))
      if (payload.task.subject_id && !subjects.some((item) => item.id === payload.task.subject_id)) {
        void reloadSubjects()
      }
      scheduleProgressReload()
      showToast(`Task created: "${normalizedTask.title}"`)
      return true
    } catch (error) {
      console.warn('Kasarita: could not save task.', error)
      mutateUserData(user.id, (d) => updateTaskQuestProgress({
        ...d,
        tasks: d.tasks.filter((item) => item.id !== localId)
      }))
      showToast(`Could not save task: ${error.message || 'Check the backend connection.'}`)
      return false
    }
  }

  async function updateTask(id, task) {
    if (!currentUser) return
    const userId = currentUser.id
    const previousTask = userData.tasks.find((item) => item.id === id)
    const updatedTask = {
      ...task,
      title: cap(task.title.trim()),
      subject: task.subject || task.category || 'General',
      priority: normalizeTaskPriority(task.priority),
      completedOn: task.status === 'Done'
        ? (previousTask?.completedOn || todayISO())
        : undefined
    }

    mutateUserData(userId, (d) => updateTaskQuestProgress({
      ...d,
      tasks: d.tasks.map((item) => item.id === id ? { ...item, ...updatedTask } : item)
    }))

    try {
      const response = await authFetch(`${API_BASE}/tasks/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          arguments: {
            title: updatedTask.title,
            subject: updatedTask.subject,
            subject_id: updatedTask.subject_id || null,
            notes: updatedTask.notes || '',
            due_date: updatedTask.due,
            priority: (updatedTask.priority || 'Medium').toLowerCase(),
            status: toApiTaskStatus(updatedTask.status)
          }
        })
      })
      let payload
      try {
        payload = await response.json()
      } catch {
        throw new Error(`Backend returned an unreadable response (HTTP ${response.status}).`)
      }
      if (!response.ok || payload.status !== 'ok' || !payload.task) {
        const detail = payload.error || payload.detail
        const message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : null
        throw new Error(message || `Task update failed with status ${response.status}`)
      }
      const savedTask = fromApiTask(payload.task)
      mutateUserData(userId, (d) => updateTaskQuestProgress({
        ...d,
        tasks: d.tasks.map((item) => item.id === id
          ? savedTask
          : item)
      }))
      scheduleProgressReload()
      showToast(`Task updated: "${updatedTask.title}"`)
      return true
    } catch (error) {
      console.warn('Kasarita: could not sync task changes.', error)
      if (previousTask) {
        mutateUserData(userId, (d) => updateTaskQuestProgress({
          ...d,
          tasks: d.tasks.map((item) => item.id === id ? previousTask : item)
        }))
      }
      const message = error instanceof TypeError && error.message === 'Failed to fetch'
        ? 'Could not reach the backend. Check that it is running and VITE_API_URL is correct.'
        : error.message
      showToast(`Could not save task changes: ${message || 'Unknown error.'}`)
      return false
    }
  }

  async function toggleTask(id) {
    const user = currentUserRef.current
    if (!user) return
    const task = userData.tasks.find((t) => t.id === id)
    if (!task) return
    const queuedAction = {
      status: task.status === 'Done' ? 'To do' : 'Done',
      completedOn: task.status === 'Done' ? undefined : todayISO(),
      originalTask: pendingTaskTogglesRef.current.has(id)
        ? pendingTaskToggleOriginalRef.current.get(id)
        : task
    }
    mutateUserData(user.id, (data) => updateTaskQuestProgress({
      ...data,
      tasks: data.tasks.map((item) => item.id === id
        ? { ...item, status: queuedAction.status, completedOn: queuedAction.completedOn }
        : item)
    }))

    if (pendingTaskTogglesRef.current.has(id)) {
      queuedTaskTogglesRef.current.set(id, queuedAction)
      return
    }

    pendingTaskTogglesRef.current.add(id)
    pendingTaskToggleOriginalRef.current.set(id, queuedAction.originalTask)
    let action = queuedAction
    try {
      while (action) {
        if (currentUserRef.current?.id !== user.id) break
        try {
          const response = await authFetch(`${API_BASE}/tasks/${id}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              arguments: { status: toApiTaskStatus(action.status) }
            })
          })
          const payload = await response.json()
          if (!response.ok || payload.status !== 'ok' || !payload.task) {
            throw new Error(payload.error || `Task update failed with status ${response.status}`)
          }

          const nextAction = queuedTaskTogglesRef.current.get(id)
          if (nextAction) {
            queuedTaskTogglesRef.current.delete(id)
            action = nextAction
            continue
          }
          if (currentUserRef.current?.id !== user.id) break
          const savedStatus = fromApiTask(payload.task).status
          mutateUserData(user.id, (data) => updateTaskQuestProgress({
            ...data,
            tasks: data.tasks.map((item) => item.id === id
              ? {
                  ...item,
                  status: savedStatus,
                  completedOn: savedStatus === 'Done'
                    ? (payload.task.completed_on || todayISO())
                    : undefined
                }
              : item)
          }))
          scheduleProgressReload()
          action = null
        } catch (error) {
          console.warn('Kasarita: could not update task status.', error)
          const nextAction = queuedTaskTogglesRef.current.get(id)
          if (nextAction) {
            queuedTaskTogglesRef.current.delete(id)
            action = nextAction
            continue
          }
          if (currentUserRef.current?.id === user.id) {
            mutateUserData(user.id, (data) => updateTaskQuestProgress({
              ...data,
              tasks: data.tasks.map((item) => item.id === id
                ? {
                    ...item,
                    status: action.originalTask.status,
                    completedOn: action.originalTask.completedOn
                  }
                : item)
            }))
            showToast('Could not update task status. Please try again.')
          }
          action = null
        }
      }
    } finally {
      pendingTaskTogglesRef.current.delete(id)
      pendingTaskToggleOriginalRef.current.delete(id)
      queuedTaskTogglesRef.current.delete(id)
    }
  }

  async function deleteTask(id) {
    const user = currentUserRef.current
    if (!user || pendingTaskDeletesRef.current.has(id)) return false
    const existing = userData.tasks.find((task) => task.id === id)
    if (!existing) return false
    const originalIndex = userData.tasks.findIndex((task) => task.id === id)
    pendingTaskDeletesRef.current.add(id)
    mutateUserData(user.id, (d) => updateTaskQuestProgress({
      ...d,
      tasks: d.tasks.filter((task) => task.id !== id)
    }))
    try {
      const response = await authFetch(`${API_BASE}/tasks/${id}`, { method: 'DELETE' })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.error || payload.detail || `Task delete failed (HTTP ${response.status}).`)
      }
      scheduleProgressReload()
      showToast('Task removed.')
      return true
    } catch (error) {
      console.warn('Kasarita: could not delete task.', error)
      mutateUserData(user.id, (d) => {
        if (d.tasks.some((task) => task.id === id)) return d
        const tasks = [...d.tasks]
        tasks.splice(Math.min(originalIndex, tasks.length), 0, existing)
        return updateTaskQuestProgress({ ...d, tasks })
      })
      showToast(`Could not delete task: ${error.message || 'Check the backend connection.'}`)
      return false
    } finally {
      pendingTaskDeletesRef.current.delete(id)
    }
  }

  async function addEvent(event) {
    const user = currentUserRef.current
    if (!user) throw new Error('Sign in before adding a schedule entry.')
    const newEvent = { ...event, id: uid() }
    if (event.type === 'Reminder') {
      const response = await authFetch(`${API_BASE}/reminders`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: event.title,
          remind_at: event.time ? `${event.date}T${event.time}:00` : event.date
        })
      })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok' || !payload.reminder) {
        throw new Error(payload.error || payload.detail || `Reminder save failed with status ${response.status}`)
      }
      newEvent.reminderId = payload.reminder.id
      updateRemindersForUser(user.id, (items) => [
        payload.reminder,
        ...items.filter((item) => item.id !== payload.reminder.id)
      ])
    }
    mutateUserData(user.id, (data) => ({
      ...data,
      events: [...data.events, newEvent]
    }))
    showToast(`Schedule entry created: "${newEvent.title}"`)
  }

  async function deleteEvent(id) {
    const user = currentUserRef.current
    if (!user) return
    const event = userData.events.find((item) => item.id === id)
    if (event?.reminderId) {
      try {
        const response = await authFetch(`${API_BASE}/reminders/${event.reminderId}`, { method: 'DELETE' })
        const payload = await response.json()
        if (!response.ok || payload.status !== 'ok') {
          throw new Error(payload.error || payload.detail || `Reminder deletion failed with status ${response.status}`)
        }
        updateRemindersForUser(user.id, (items) => items.filter((item) => item.id !== event.reminderId))
      } catch (error) {
        console.warn('Kasarita: could not delete saved reminder.', error)
        showToast(error.message || 'Could not delete the reminder. Please try again.')
        return
      }
    }
    mutateUserData(user.id, (data) => ({
      ...data,
      events: data.events.filter((event) => event.id !== id)
    }))
    showToast('Schedule entry removed.')
  }

  async function sendWebChatMessage(text) {
    const message = text.trim()
    if (!message || !currentUser) return
    addMessage('user', message, 'web')

    try {
      const activePomodoro = studyTimerState.pomodoroProgram
      const pomodoroContext = activePomodoro?.userId === currentUser.id
        ? {
            count: activePomodoro.blocks.length,
            current_index: activePomodoro.currentIndex,
            phase: activePomodoro.phase
          }
        : null
      const response = await authFetch(`${API_BASE}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: message,
          session_id: currentUser.id,
          pomodoro_context: pomodoroContext
        })
      })
      const data = await response.json()
      if (!response.ok) {
        throw new Error(data.detail || `Chat request failed with status ${response.status}`)
      }
      if (data.reply) addMessage('assistant', data.reply, 'web')
      refreshConversationHistory(currentUser.id).catch((error) => {
        console.warn('Kasarita: could not refresh saved conversation IDs.', error)
      })
      if (data.status === 'ok' && data.intent === 'command') {
        reloadTasks()
        reloadReminders()
      }
    } catch (error) {
      console.warn('Kasarita: could not send chat message.', error)
      addMessage('assistant', 'Sorry, I could not reach the server. Please check the backend is running.', 'web')
    }
  }

  async function clearChatMemory() {
    if (!currentUser) return
    try {
      const response = await authFetch(
        `${API_BASE}/memory?session_id=${encodeURIComponent(currentUser.id)}`,
        { method: 'DELETE' }
      )
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.detail || `Conversation clear failed (HTTP ${response.status}).`)
      }
      mutateUserData(currentUser.id, (data) => ({ ...data, messages: [] }))
      showToast('Conversation memory cleared.')
    } catch (error) {
      console.warn('Kasarita: could not clear conversation history.', error)
      showToast(error.message || 'Could not clear conversation history.')
    }
  }

  async function deleteChatMessage(message) {
    const user = currentUserRef.current
    if (!user || !message?.id) return

    try {
      let memoryId = message.memoryId
      if (!memoryId) {
        const response = await authFetch(
          `${API_BASE}/memory?session_id=${encodeURIComponent(user.id)}&limit=${MAX_CACHED_MESSAGES}`
        )
        const payload = await response.json()
        if (!response.ok || !Array.isArray(payload.messages)) {
          throw new Error(payload.detail || `Conversation history load failed (HTTP ${response.status}).`)
        }
        const matches = payload.messages.filter((savedMessage) => (
          savedMessage.role === message.role &&
          savedMessage.content === message.content &&
          savedMessage.id
        ))
        if (matches.length) {
          const timestamp = Date.parse(message.timestamp || '')
          matches.sort((left, right) => (
            Math.abs(Date.parse(left.created_at || '') - timestamp) -
            Math.abs(Date.parse(right.created_at || '') - timestamp)
          ))
          memoryId = String(matches[0].id)
        }
      }

      if (memoryId) {
        const response = await authFetch(
          `${API_BASE}/memory/${encodeURIComponent(memoryId)}?session_id=${encodeURIComponent(user.id)}`,
          { method: 'DELETE' }
        )
        const payload = await response.json()
        if (!response.ok || payload.status !== 'ok') {
          throw new Error(payload.detail || `Message deletion failed (HTTP ${response.status}).`)
        }
      }

      mutateUserData(user.id, (data) => ({
        ...data,
        messages: data.messages.filter((item) => item.id !== message.id)
      }))
      showToast('Message deleted.')
    } catch (error) {
      console.warn('Kasarita: could not delete conversation message.', error)
      showToast(error.message || 'Could not delete the message.')
    }
  }


  async function register(name, email, password) {
    email = email.trim().toLowerCase()
    try {
      const response = await fetch(`${SUPABASE_URL}/auth/v1/signup`, {
        method: 'POST',
        headers: { apikey: SUPABASE_ANON_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, data: { full_name: name.trim() } })
      })
      const payload = await response.json()
      if (!response.ok) {
        const error = payload.msg || payload.error_description || 'Could not create account.'
        if (error.toLowerCase().includes('rate limit')) {
          return { ok: false, error: 'Supabase email limit reached. Wait before trying again, or disable email confirmation for local testing.' }
        }
        return { ok: false, error }
      }
      if (!payload.access_token) return { ok: true, message: 'Account created. Confirm your email, then sign in.' }
      setState((s) => ({
        ...s,
        users: [{ id: payload.user.id, name: name.trim(), email }],
        data: { ...clearCachedGamification(s.data), [payload.user.id]: defaultUserData() },
        currentUserId: payload.user.id,
        authToken: payload.access_token,
        refreshToken: payload.refresh_token || null
      }))
      return { ok: true }
    } catch (error) {
      return { ok: false, error: 'Could not reach the authentication service.' }
    }
  }

  async function login(email, password) {
    email = email.trim().toLowerCase()
    try {
      const response = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
        method: 'POST',
        headers: { apikey: SUPABASE_ANON_KEY, 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password })
      })
      const payload = await response.json()
      if (!response.ok) {
        const error = payload.error_description || payload.msg || 'Invalid email or password.'
        if (error.toLowerCase().includes('email not confirmed')) {
          return { ok: false, error: 'Please confirm your email address before signing in.' }
        }
        return { ok: false, error }
      }
      const user = { id: payload.user.id, name: payload.user.user_metadata?.full_name || email.split('@')[0], email }
      setState((s) => ({
        ...s,
        users: [user],
        data: {
          ...clearCachedGamification(s.data),
          [user.id]: {
            ...defaultUserData(),
            profileImage: s.data[user.id]?.profileImage || null,
            subjectAccentColor: s.data[user.id]?.subjectAccentColor || DEFAULT_SUBJECT_ACCENT_COLOR,
            appAccentColor: s.data[user.id]?.appAccentColor || null,
            notificationPreferences: {
              ...DEFAULT_NOTIFICATION_PREFERENCES,
              ...(s.data[user.id]?.notificationPreferences || {})
            },
            progressNotificationSnapshot: s.data[user.id]?.progressNotificationSnapshot || null
          }
        },
        currentUserId: user.id,
        authToken: payload.access_token,
        refreshToken: payload.refresh_token || null
      }))
      return { ok: true }
    } catch (error) {
      return { ok: false, error: 'Could not reach the authentication service.' }
    }

  }

  async function enrollChip(chipUid) {
    const response = await authFetch(`${API_BASE}/auth/chip/enroll`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chip_uid: chipUid.trim() })
    })
    const payload = await response.json()
    if (!response.ok) throw new Error(payload.detail || 'Card enrollment failed.')
    return payload
  }

  async function unlinkChip() {
    const response = await authFetch(`${API_BASE}/auth/chip/enroll`, {
      method: 'DELETE'
    })
    const payload = await response.json()
    if (!response.ok) throw new Error(payload.detail || 'Could not unlink the RFID card.')
    return payload
  }

  function logout() {
    setState((s) => ({ ...s, currentUserId: null, authToken: null, refreshToken: null, users: [] }))
    setRoute('dashboard')
  }

  const value = {
    state,
    currentUser,
    userData,
    authFetch,
    reminders,
    subjects,
    studySessions,
    remindersLoadError,
    markReminderDone,
    deleteReminder,
    updateReminder,
    level,
    xp,
    theme,
    setTheme,
    currentLevelXp,
    xpToNextLevel,
    route,
    setRoute,
    modal,
    openModal: (type, payload = null) => setModal({ type, payload }),
    closeModal: () => setModal({ type: null, payload: null }),
    toast,
    showToast,
    notifications: userData.notifications || [],
    notificationPreferences: {
      ...DEFAULT_NOTIFICATION_PREFERENCES,
      ...(userData.notificationPreferences || {})
    },
    setProfileImage,
    setAppAccentColor,
    updateProfileName,
    setNotificationPreference,
    addNotification,
    markNotificationRead,
    markAllNotificationsRead,
    deleteNotification,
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
    completeStudySession,
    addSubject,
    renameSubject,
    archiveSubject,
    addTask,
    updateTask,
    toggleTask,
    deleteTask,
    addEvent,
    deleteEvent,
    sendWebChatMessage,
    clearChatMemory,
    deleteChatMessage,
    register,
    login,
    enrollChip,
    unlinkChip,
    logout
  }

  return (
    <AppContext.Provider value={value}>
      <StudyTimerProvider>{children}</StudyTimerProvider>
    </AppContext.Provider>
  )
}

export function useApp() {
  const ctx = useContext(AppContext)
  if (!ctx) throw new Error('useApp must be used within AppProvider')
  return ctx
}

export function useStudyTimer() {
  const ctx = useContext(StudyTimerContext)
  if (!ctx) throw new Error('useStudyTimer must be used within AppProvider')
  return ctx
}
