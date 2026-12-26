import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { uid, todayISO, fmtDate, cap, normalizeTaskPriority } from '../utils.js'
import { DEFAULT_SUBJECT_NAMES } from '../subjectConfig.js'

const STORAGE_KEY = 'kasarita_state_v3'
const THEME_STORAGE_KEY = 'kasarita_theme'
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

const AppContext = createContext(null)

const INITIAL_ACHIEVEMENTS = [
  { id: 'ach_1', name: 'First Study', description: 'Complete your first study session.', xpReward: 50, unlocked: false, icon: '🎓' },
  { id: 'ach_2', name: 'Task Crusher', description: 'Complete 5 tasks in total.', xpReward: 100, unlocked: false, icon: '⚡' },
  { id: 'ach_3', name: 'Deep Focus', description: 'Complete a 30-minute focus session.', xpReward: 75, unlocked: false, icon: '🧠' },
  { id: 'ach_4', name: 'Streak Master', description: 'Maintain a 5-day study streak.', xpReward: 150, unlocked: false, icon: '🔥' },
  { id: 'ach_5', name: 'Deadline Crusher', description: 'Complete 3 tasks before their due date.', xpReward: 100, unlocked: false, icon: '🎯' }
]

const INITIAL_QUESTS = [
  { id: 'q_1', title: 'Complete 2 pending tasks', xpReward: 25, completed: false },
  { id: 'q_2', title: 'Focus study for 25 minutes', xpReward: 35, completed: false },
  { id: 'q_3', title: 'Ask Kasarita AI a study question', xpReward: 20, completed: false }
]

function fromApiTask(task) {
  const status = String(task.status || '').trim().toLowerCase().replace(/_/g, ' ')
  return {
    id: task.id,
    title: task.title,
    subject: task.subject || task.category || 'General',
    priority: normalizeTaskPriority(task.priority),
    status: status === 'completed' || status === 'done'
      ? 'Done'
      : status === 'in progress'
        ? 'In progress'
        : 'To do',
    due: task.due_date || null,
    notes: task.notes || '',
    completedOn: status === 'completed' || status === 'done' ? task.completed_on : undefined
  }
}

function toApiTaskStatus(status) {
  if (status === 'Done') return 'completed'
  if (status === 'In progress') return 'in_progress'
  return 'pending'
}

function defaultUserData() {
  return {
    profileImage: null,
    tasks: [],
    events: [],
    messages: [],
    notifications: [],
    dismissedNotificationKeys: [],
    notificationPreferences: { ...DEFAULT_NOTIFICATION_PREFERENCES },
    gamification: {
      xp: 0,
      streak: 0,
      lastStudyDate: null,
      achievements: INITIAL_ACHIEVEMENTS,
      quests: INITIAL_QUESTS,
      subjects: [...DEFAULT_SUBJECT_NAMES],
      subjectTime: {}
    }
  }
}

function mergeProgressItems(defaultItems, localItems, remoteItems, completionField) {
  const items = new Map()
  const collections = [defaultItems, localItems, remoteItems]
  collections.forEach((collection) => {
    if (!Array.isArray(collection)) return
    collection.forEach((item) => {
      if (!item || typeof item.id !== 'string') return
      const previous = items.get(item.id)
      items.set(item.id, {
        ...previous,
        ...item,
        [completionField]: Boolean(previous?.[completionField] || item[completionField])
      })
    })
  })
  return Array.from(items.values())
}

function defaultState() {
  return {
    users: [],
    currentUserId: null,
    authToken: null,
    refreshToken: null,
    data: {},
    device: { connected: true, wakeWord: false, lastSync: new Date().toISOString() }
  }
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return defaultState()
    const parsed = JSON.parse(raw)
    if (!parsed.data || !parsed.authToken || !parsed.refreshToken || parsed.users?.some((user) => user.password)) return defaultState()
    parsed.data = Object.fromEntries(
      Object.entries(parsed.data).map(([userId, data]) => [
        userId,
        {
          ...data,
          tasks: (data.tasks || []).map((task) => ({
            ...task,
            priority: normalizeTaskPriority(task.priority)
          })),
          gamification: {
            ...defaultUserData().gamification,
            ...(data.gamification || {}),
            achievements: mergeProgressItems(
              INITIAL_ACHIEVEMENTS,
              data.gamification?.achievements,
              null,
              'unlocked'
            ),
            quests: mergeProgressItems(
              INITIAL_QUESTS,
              data.gamification?.quests,
              null,
              'completed'
            )
          }
        }
      ])
    )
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

export function AppProvider({ children }) {
  const [state, setState] = useState(loadState)
  const [theme, setTheme] = useState(loadTheme)
  const [reminders, setReminders] = useState([])
  const [remindersLoadError, setRemindersLoadError] = useState(false)
  const [route, setRoute] = useState('dashboard')
  const [modal, setModal] = useState({ type: null, payload: null })
  const [toast, setToast] = useState('')
  const toastTimer = useRef(null)
  const wsRef = useRef(null)
  const recentRealtimeEventsRef = useRef(new Map())
  const progressSaveChainRef = useRef(Promise.resolve())
  const refreshPromiseRef = useRef(null)
  const pendingTaskTogglesRef = useRef(new Set())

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

  function syncProgress(progress) {
    progressSaveChainRef.current = progressSaveChainRef.current
      .catch(() => {})
      .then(() => authFetch(`${API_BASE}/progress`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ progress })
      }))
      .catch((error) => {
        console.warn('Kasarita: could not save study progress.', error)
      })
  }

  // Active Study Session Timer State
  const [studyTimer, setStudyTimer] = useState({
    isRunning: false,
    subject: 'Coding',
    durationMinutes: 25,
    secondsLeft: 1500
  })

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
    } catch (e) {
      console.warn('Kasarita: could not save state.', e)
    }
  }, [state])

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme)
    } catch (e) {
      console.warn('Kasarita: could not save theme preference.', e)
    }
  }, [theme])

  // Study Timer Interval Tick
  useEffect(() => {
    let interval = null
    if (studyTimer.isRunning && studyTimer.secondsLeft > 0) {
      interval = setInterval(() => {
        setStudyTimer((prev) => ({ ...prev, secondsLeft: prev.secondsLeft - 1 }))
      }, 1000)
    } else if (studyTimer.isRunning && studyTimer.secondsLeft === 0) {
      setStudyTimer((prev) => ({ ...prev, isRunning: false }))
      completeStudySession(studyTimer.subject, studyTimer.durationMinutes)
    }
    return () => clearInterval(interval)
  }, [studyTimer.isRunning, studyTimer.secondsLeft])

  function showToast(msg) {
    setToast(msg)
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(''), 3000)
  }

  const currentUser = state.users.find((u) => u.id === state.currentUserId) || state.users[0] || null
  const userData = currentUser
    ? state.data[currentUser.id] || defaultUserData()
    : defaultUserData()

  const currentUserRef = useRef(currentUser)
  useEffect(() => {
    currentUserRef.current = currentUser
  }, [currentUser])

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
      if (sourceKey && (
        notifications.some((item) => item.sourceKey === sourceKey) ||
        (currentData.dismissedNotificationKeys || []).includes(sourceKey)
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
            notifications: [notification, ...notifications].slice(0, 100),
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
      const notification = (currentData.notifications || []).find((item) => item.id === notificationId)
      return {
        ...s,
        data: {
          ...s.data,
          [user.id]: {
            ...currentData,
            notifications: (currentData.notifications || []).filter((item) => item.id !== notificationId),
            dismissedNotificationKeys: notification?.sourceKey
              ? [...new Set([...(currentData.dismissedNotificationKeys || []), notification.sourceKey])].slice(-100)
              : currentData.dismissedNotificationKeys || []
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
        tasks: [...(existing.tasks || [])],
        events: [...(existing.events || [])],
        messages: [...(existing.messages || [])],
        notifications: [...(existing.notifications || [])],
        dismissedNotificationKeys: [...(existing.dismissedNotificationKeys || [])],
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
      const completedTasks = next.tasks.filter((task) => task.status === 'Done')
      const studyMinutes = Object.values(next.gamification.subjectTime).reduce((sum, minutes) => sum + minutes, 0)
      const onTimeTasks = completedTasks.filter((task) => task.due && task.completedOn && task.completedOn <= task.due)
      const achievementChecks = [
        studyMinutes > 0,
        completedTasks.length >= 5,
        studyMinutes >= 30,
        (next.gamification.streak || 0) >= 5,
        onTimeTasks.length >= 3
      ]
      next.gamification.achievements = next.gamification.achievements.map((achievement, index) => {
        if (achievement.unlocked || !achievementChecks[index]) return achievement
        next.gamification.xp = (next.gamification.xp || 0) + achievement.xpReward
        showToast(`Achievement unlocked: ${achievement.name} (+${achievement.xpReward} XP)`)
        return { ...achievement, unlocked: true }
      })
      const questChecks = [
        completedTasks.length >= 2,
        studyMinutes >= 25,
        next.messages.some((message) => message.role === 'user')
      ]
      next.gamification.quests = next.gamification.quests.map((quest, index) => {
        if (quest.completed || !questChecks[index]) return quest
        next.gamification.xp = (next.gamification.xp || 0) + quest.xpReward
        showToast(`Quest completed: ${quest.title} (+${quest.xpReward} XP)`)
        return { ...quest, completed: true }
      })
      syncProgress(next.gamification)
      return { ...s, data: { ...s.data, [userId]: next } }
    })
  }

  function awardXp(amount, reason) {
    const user = currentUserRef.current
    if (!user) return
    const oldXp = userData.gamification?.xp || 0
    const newXp = oldXp + amount
    const oldLevel = Math.floor(oldXp / 250) + 1
    const newLevel = Math.floor(newXp / 250) + 1
    mutateUserData(user.id, (d) => {
      d.gamification.xp = newXp
      return d
    })
    if (newLevel > oldLevel) {
      showToast(`🎉 LEVEL UP! You reached Level ${newLevel}! (+${amount} XP)`)
      addNotification('reward', 'Level up!', `You reached Level ${newLevel} · +${amount} XP`)
    } else {
      showToast(`+${amount} XP earned: ${reason}`)
    }
  }

  function reloadTasks() {
    const user = currentUserRef.current
    if (!user) return
    authFetch(`${API_BASE}/tasks`)
      .then((res) => (res.ok ? res.json() : Promise.reject()))
      .then(({ tasks }) => {
        if (Array.isArray(tasks)) {
          mutateUserData(user.id, (d) => ({
            ...d,
            tasks: tasks.map(fromApiTask)
          }))
        }
      })
      .catch(() => {})
  }

  function reloadProgress() {
    const user = currentUserRef.current
    if (!user) return
    authFetch(`${API_BASE}/progress`)
      .then((res) => (res.ok ? res.json() : Promise.reject()))
      .then(({ progress }) => {
        if (!progress || typeof progress !== 'object') return
        setState((s) => ({
          ...s,
          data: {
            ...s.data,
            [user.id]: {
              ...(s.data[user.id] || defaultUserData()),
              gamification: {
                ...defaultUserData().gamification,
                ...(s.data[user.id]?.gamification || {}),
                ...progress,
                xp: Math.max(
                  s.data[user.id]?.gamification?.xp || 0,
                  progress.xp || 0
                ),
                achievements: mergeProgressItems(
                  INITIAL_ACHIEVEMENTS,
                  s.data[user.id]?.gamification?.achievements,
                  progress.achievements,
                  'unlocked'
                ),
                quests: mergeProgressItems(
                  INITIAL_QUESTS,
                  s.data[user.id]?.gamification?.quests,
                  progress.quests,
                  'completed'
                )
              }
            }
          }
        }))
      })
      .catch((error) => console.warn('Kasarita: could not load study progress.', error))
  }

  function reloadReminders() {
    authFetch(`${API_BASE}/reminders`)
      .then((res) => {
        if (!res.ok) throw new Error(`Reminder request failed with status ${res.status}`)
        return res.json()
      })
      .then(({ reminders: savedReminders }) => {
        if (!Array.isArray(savedReminders)) {
          throw new Error('Reminder response did not contain a reminders list')
        }
        setReminders(savedReminders)
        setRemindersLoadError(false)
      })
      .catch((error) => {
        console.warn('Kasarita: could not load reminders.', error)
        setRemindersLoadError(true)
      })
  }

  async function markReminderDone(reminderId) {
    try {
      const response = await authFetch(`${API_BASE}/reminders/${reminderId}`, { method: 'PATCH' })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.error || `Reminder update failed with status ${response.status}`)
      }
      setReminders((items) => items.map((item) =>
        item.id === reminderId ? payload.reminder : item
      ))
      showToast('Reminder marked as done.')
    } catch (error) {
      console.warn('Kasarita: could not complete reminder.', error)
      showToast('Could not mark reminder as done. Please try again.')
    }
  }

  async function deleteReminder(reminderId) {
    try {
      const response = await authFetch(`${API_BASE}/reminders/${reminderId}`, { method: 'DELETE' })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok') {
        throw new Error(payload.error || `Reminder deletion failed with status ${response.status}`)
      }
      setReminders((items) => items.filter((item) => item.id !== reminderId))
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
    reloadTasks()
    reloadReminders()
    reloadProgress()
  }, [currentUser?.id])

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
      d.messages = [...(d.messages || []), msg]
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


  function startStudySession(subject = 'Coding', minutes = 25) {
    setStudyTimer({
      isRunning: true,
      subject,
      durationMinutes: minutes,
      secondsLeft: minutes * 60
    })
    showToast(`Started ${minutes}-minute focus session for ${subject}!`)
  }

  function pauseStudySession() {
    setStudyTimer((prev) => ({ ...prev, isRunning: false }))
  }

  function resumeStudySession() {
    setStudyTimer((prev) => ({ ...prev, isRunning: true }))
  }

  function completeStudySession(subject, minutes) {
    if (!currentUser) return
    mutateUserData(currentUser.id, (d) => {
      const currentSubTime = d.gamification.subjectTime[subject] || 0
      d.gamification.subjectTime[subject] = currentSubTime + minutes

      // Check streak
      if (d.gamification.lastStudyDate !== todayISO()) {
        const previous = d.gamification.lastStudyDate
        const daysSincePrevious = previous
          ? Math.round((Date.parse(`${todayISO()}T00:00:00Z`) - Date.parse(`${previous}T00:00:00Z`)) / 86400000)
          : null
        d.gamification.streak = daysSincePrevious === 1
          ? (d.gamification.streak || 0) + 1
          : 1
        d.gamification.lastStudyDate = todayISO()
      }
      return d
    })

    awardXp(25 + Math.floor(minutes / 2), `Completed ${minutes}m ${subject} study session`)
    addNotification('study', 'Study session complete', `${subject} · ${minutes} minutes`)
    addMessage('assistant', `Awesome job! You completed a ${minutes}-minute ${subject} study session and earned XP!`, 'web')
  }

  function updateSubjects(subjects, renamedSubjects = {}) {
    const normalizedSubjects = subjects.map((subject) => subject.trim()).filter(Boolean)
    const uniqueSubjects = new Set(normalizedSubjects.map((subject) => subject.toLocaleLowerCase()))
    const user = currentUserRef.current
    if (!user || uniqueSubjects.size !== normalizedSubjects.length || normalizedSubjects.length === 0) {
      return false
    }

    mutateUserData(user.id, (d) => {
      const subjectTime = { ...(d.gamification.subjectTime || {}) }
      Object.entries(renamedSubjects).forEach(([oldName, newName]) => {
        if (oldName === newName || !Object.prototype.hasOwnProperty.call(subjectTime, oldName)) return
        subjectTime[newName] = (subjectTime[newName] || 0) + subjectTime[oldName]
        delete subjectTime[oldName]
      })
      d.gamification.subjects = normalizedSubjects
      d.gamification.subjectTime = subjectTime
      return d
    })
    return true
  }

  function addTask(task) {
    if (!currentUser) return
    const localId = uid()
    const normalizedTask = {
      ...task,
      title: cap(task.title.trim()),
      priority: normalizeTaskPriority(task.priority)
    }
    authFetch(`${API_BASE}/tasks`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        arguments: {
          title: normalizedTask.title,
          subject: normalizedTask.subject || normalizedTask.category || 'General',
          due_date: normalizedTask.due || null,
          priority: (normalizedTask.priority || 'Medium').toLowerCase(),
          status: toApiTaskStatus(normalizedTask.status)
        }
      })
    })
      .then((res) => res.json())
      .then((payload) => {
        if (payload.status === 'ok') {
          mutateUserData(currentUser.id, (d) => ({
            ...d,
            tasks: [fromApiTask(payload.task), ...d.tasks.filter((item) => item.id !== localId)]
          }))
      } else {
        showToast('Task saved locally, but could not sync. Update the backend task schema and try again.')
      }
    })
    .catch((error) => {
      console.warn('Kasarita: could not sync task creation.', error)
      showToast('Task saved locally, but could not sync with the backend.')
    })

    mutateUserData(currentUser.id, (d) => {
      d.tasks = [{ id: localId, completedOn: normalizedTask.status === 'Done' ? todayISO() : undefined, ...normalizedTask }, ...d.tasks]
      return d
    })
    showToast(`Task created: "${normalizedTask.title}"`)
  }

  async function updateTask(id, task) {
    if (!currentUser) return
    const userId = currentUser.id
    const updatedTask = {
      ...task,
      title: cap(task.title.trim()),
      subject: task.subject || task.category || 'General',
      priority: normalizeTaskPriority(task.priority)
    }
    const previousTask = userData.tasks.find((item) => item.id === id)

    mutateUserData(userId, (d) => ({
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
      mutateUserData(userId, (d) => ({
        ...d,
        tasks: d.tasks.map((item) => item.id === id
          ? { ...item, status: savedTask.status, completedOn: savedTask.completedOn }
          : item)
      }))
      showToast(`Task updated: "${updatedTask.title}"`)
      return true
    } catch (error) {
      console.warn('Kasarita: could not sync task changes.', error)
      if (previousTask) {
        mutateUserData(userId, (d) => ({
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
    if (!user || pendingTaskTogglesRef.current.has(id)) return
    const task = userData.tasks.find((t) => t.id === id)
    if (!task) return
    const isNowDone = task.status !== 'Done'
    pendingTaskTogglesRef.current.add(id)
    try {
      const response = await authFetch(`${API_BASE}/tasks/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ arguments: { status: isNowDone ? 'completed' : 'pending' } })
      })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok' || !payload.task) {
        throw new Error(payload.error || `Task update failed with status ${response.status}`)
      }

      const savedStatus = fromApiTask(payload.task).status
      mutateUserData(user.id, (data) => ({
        ...data,
        tasks: data.tasks.map((item) => item.id === id
          ? {
              ...item,
              status: savedStatus,
              completedOn: savedStatus === 'Done' ? (payload.task.completed_on || todayISO()) : undefined
            }
          : item)
      }))
      if (savedStatus === 'Done') {
        awardXp(10, `Completed task "${task.title}"`)
      }
    } catch (error) {
      console.warn('Kasarita: could not update task status.', error)
      showToast('Could not update task status. Please try again.')
    } finally {
      pendingTaskTogglesRef.current.delete(id)
    }
  }

  function deleteTask(id) {
    if (!currentUser) return
    authFetch(`${API_BASE}/tasks/${id}`, { method: 'DELETE' }).catch(() => {})
    mutateUserData(currentUser.id, (d) => {
      d.tasks = d.tasks.filter((t) => t.id !== id)
      return d
    })
    showToast('Task removed.')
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
          remind_at: `${event.date}T${event.time}:00`
        })
      })
      const payload = await response.json()
      if (!response.ok || payload.status !== 'ok' || !payload.reminder) {
        throw new Error(payload.error || payload.detail || `Reminder save failed with status ${response.status}`)
      }
      newEvent.reminderId = payload.reminder.id
      setReminders((items) => [payload.reminder, ...items.filter((item) => item.id !== payload.reminder.id)])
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
        setReminders((items) => items.filter((item) => item.id !== event.reminderId))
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
      const response = await authFetch(`${API_BASE}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: message, session_id: currentUser.id })
      })
      const data = await response.json()
      if (!response.ok) {
        throw new Error(data.detail || `Chat request failed with status ${response.status}`)
      }
      if (data.reply) addMessage('assistant', data.reply, 'web')
      if (data.status === 'ok' && data.intent === 'command') {
        reloadTasks()
        reloadReminders()
      }
    } catch (error) {
      console.warn('Kasarita: could not send chat message.', error)
      addMessage('assistant', 'Sorry, I could not reach the server. Please check the backend is running.', 'web')
    }
  }

  function clearChatMemory() {
    if (!currentUser) return
    authFetch(`${API_BASE}/memory`, { method: 'DELETE' }).catch(() => {})
    mutateUserData(currentUser.id, (d) => {
      d.messages = []
      return d
    })
    showToast('Conversation memory cleared.')
  }


  function completeQuest(questId) {
    if (!currentUser) return
    const quest = userData.gamification?.quests?.find((q) => q.id === questId)
    if (!quest || quest.completed) return

    mutateUserData(currentUser.id, (d) => {
      d.gamification.quests = d.gamification.quests.map((q) =>
        q.id === questId ? { ...q, completed: true } : q
      )
      return d
    })
    awardXp(quest.xpReward || 30, `Completed Quest: ${quest.title}`)
    addNotification('reward', 'Quest completed', `${quest.title} · +${quest.xpReward || 30} XP`)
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
      setState((s) => ({ ...s, users: [{ id: payload.user.id, name: name.trim(), email }], data: { ...s.data, [payload.user.id]: defaultUserData() }, currentUserId: payload.user.id, authToken: payload.access_token, refreshToken: payload.refresh_token || null }))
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
      setState((s) => ({ ...s, users: [user], data: { ...s.data, [user.id]: defaultUserData() }, currentUserId: user.id, authToken: payload.access_token, refreshToken: payload.refresh_token || null }))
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

  async function loginWithChip() {
    const start = await fetch(`${API_BASE}/auth/chip/login/start`, { method: 'POST' })
    const challenge = await start.json()
    if (!start.ok) throw new Error(challenge.detail || 'Could not start RFID sign-in.')

    const deadline = Date.now() + (challenge.expires_in || 60) * 1000
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 750))
      const response = await fetch(`${API_BASE}/auth/chip/login/status/${challenge.challenge_id}`)
      const payload = await response.json()
      if (response.status === 404 || response.status === 410) {
        throw new Error(payload.detail || 'RFID sign-in expired.')
      }
      if (!response.ok) throw new Error(payload.detail || 'RFID sign-in failed.')
      if (payload.status === 'authenticated') {
        const user = {
          id: payload.user.id,
          name: payload.user.name || payload.user.email?.split('@')[0] || 'RFID Student',
          email: payload.user.email || ''
        }
        setState((s) => ({
          ...s,
          users: [user],
          data: { ...s.data, [user.id]: s.data[user.id] || defaultUserData() },
          currentUserId: user.id,
          authToken: payload.access_token,
          refreshToken: payload.refresh_token || null
        }))
        setRoute('dashboard')
        return { ok: true }
      }
    }
    throw new Error('No linked card was detected before the sign-in window expired.')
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
    remindersLoadError,
    markReminderDone,
    deleteReminder,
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
    setNotificationPreference,
    addNotification,
    markNotificationRead,
    markAllNotificationsRead,
    deleteNotification,
    studyTimer,
    startStudySession,
    pauseStudySession,
    resumeStudySession,
    completeStudySession,
    updateSubjects,
    awardXp,
    addTask,
    updateTask,
    toggleTask,
    deleteTask,
    addEvent,
    deleteEvent,
    sendWebChatMessage,
    clearChatMemory,
    completeQuest,
    register,
    login,
    loginWithChip,
    enrollChip,
    logout
  }

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}

export function useApp() {
  const ctx = useContext(AppContext)
  if (!ctx) throw new Error('useApp must be used within AppProvider')
  return ctx
}
