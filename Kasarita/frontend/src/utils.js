export function uid() {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4)
}

export function todayISO() {
  return new Date().toISOString().slice(0, 10)
}

export function fmtDate(iso) {
  if (!iso) return 'No date'
  const d = new Date(iso + 'T00:00:00')
  if (isNaN(d)) return iso
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function fmtDateTime(iso) {
  const d = new Date(iso)
  if (isNaN(d)) return ''
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function cap(s) {
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function sortTasksByPriorityAndDueDate(tasks) {
  const priorityOrder = { high: 0, medium: 1, low: 2, normal: 3 }
  const statusOrder = { 'in progress': 0, 'to do': 1, done: 2 }

  return [...tasks].sort((a, b) => {
    const doneDiff = Number(a.status === 'Done') - Number(b.status === 'Done')
    if (doneDiff !== 0) return doneDiff

    const priorityDiff =
      (priorityOrder[(a.priority || '').toLowerCase()] ?? 99) -
      (priorityOrder[(b.priority || '').toLowerCase()] ?? 99)
    if (priorityDiff !== 0) return priorityDiff

    const dateDiff = (a.due || '9999-12-31').localeCompare(b.due || '9999-12-31')
    if (dateDiff !== 0) return dateDiff

    return (statusOrder[(a.status || '').toLowerCase()] ?? 99) -
      (statusOrder[(b.status || '').toLowerCase()] ?? 99)
  })
}

export function parseLooseDate(raw) {
  const s = raw.trim().toLowerCase()
  const d = new Date()
  if (s === 'today') return todayISO()
  if (s === 'tomorrow') {
    d.setDate(d.getDate() + 1)
    return d.toISOString().slice(0, 10)
  }
  const parsed = new Date(s)
  if (!isNaN(parsed)) return parsed.toISOString().slice(0, 10)
  return null
}

export function computeStats(tasks, now = new Date()) {
  const total = tasks.length
  const statusOf = (task) => {
    const status = (task.status || '').toLowerCase()
    if (status === 'done' || status === 'completed') return 'Done'
    if (status === 'in progress' || status === 'in_progress') return 'In progress'
    return 'To do'
  }
  const priorityOf = (task) => {
    const priority = (task.priority || '').toLowerCase()
    if (priority === 'high') return 'High'
    if (priority === 'medium') return 'Medium'
    if (priority === 'low') return 'Low'
    if (priority === 'normal') return 'Normal'
    return 'Other'
  }
  const statusCounts = { 'To do': 0, 'In progress': 0, Done: 0 }
  const byPriority = { High: 0, Medium: 0, Low: 0, Normal: 0, Other: 0 }
  const bySubject = new Map()

  tasks.forEach((task) => {
    statusCounts[statusOf(task)]++
    byPriority[priorityOf(task)]++
    const subject = task.subject?.trim() || 'General'
    bySubject.set(subject, (bySubject.get(subject) || 0) + 1)
  })

  const completed = statusCounts.Done
  const openTasks = total - completed
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const dateKey = (date) => [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0')
  ].join('-')
  const todayKey = dateKey(today)
  const overdue = tasks.filter((task) =>
    statusOf(task) !== 'Done' && task.due && task.due < todayKey
  ).length

  const days = []
  for (let i = 6; i >= 0; i--) {
    const dt = new Date(today)
    dt.setDate(dt.getDate() - i)
    days.push(dateKey(dt))
  }
  const weekly = days.map((day) => tasks.filter((task) =>
    statusOf(task) === 'Done' &&
    typeof task.completedOn === 'string' &&
    task.completedOn.slice(0, 10) === day
  ).length)

  let streak = 0
  for (let i = 0; i < days.length; i++) {
    const idx = days.length - 1 - i
    if (weekly[idx] > 0) streak++
    else break
  }

  return {
    total,
    completed,
    openTasks,
    overdue,
    rate: total ? Math.round((completed / total) * 100) : 0,
    byPriority,
    byStatus: Object.entries(statusCounts).map(([name, value]) => ({ name, value })),
    bySubject: [...bySubject.entries()]
      .map(([name, value]) => ({ name, value }))
      .sort((a, b) => b.value - a.value || a.name.localeCompare(b.name)),
    days,
    weekly,
    streak
  }
}

export function speak(text) {
  try {
    if ('speechSynthesis' in window && text) {
      const cleanText = text
        .replace(/```[\s\S]*?```/g, '')
        .replace(/`([^`]+)`/g, '$1')
        .replace(/[*#~_`|\[\]{}]/g, '')
        .replace(/[-_]{2,}/g, ' ')
        .trim()

      if (!cleanText) return

      const u = new SpeechSynthesisUtterance(cleanText)
      u.rate = 1.0
      u.pitch = 1.05
      window.speechSynthesis.cancel()
      window.speechSynthesis.speak(u)
    }
  } catch (e) {
    // speech synthesis unavailable
  }
}

