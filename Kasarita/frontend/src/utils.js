export function uid() {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4)
}

function dateKeyInManila(value) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Manila',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit'
  }).formatToParts(value)
  const values = Object.fromEntries(parts.map(({ type, value: part }) => [type, part]))
  return `${values.year}-${values.month}-${values.day}`
}

export function todayISO() {
  return dateKeyInManila(new Date())
}

export function fmtDate(iso) {
  if (!iso) return 'No date'
  const d = new Date(`${iso}T12:00:00+08:00`)
  if (isNaN(d)) return iso
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'Asia/Manila' })
}

export function fmtDateTime(iso) {
  const d = new Date(iso)
  if (isNaN(d)) return ''
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'Asia/Manila'
  })
}

export function manilaDateTimeParts(value) {
  if (typeof value !== 'string' || !value) return { date: todayISO(), time: '09:00' }
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return { date: value, time: '09:00' }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return { date: todayISO(), time: '09:00' }
  return {
    date: dateKeyInManila(date),
    time: date.toLocaleTimeString('en-GB', {
      timeZone: 'Asia/Manila',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23'
    })
  }
}

export function cap(s) {
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function normalizeTaskPriority(priority) {
  const normalized = String(priority || '').trim().toLowerCase()
  return ['high', 'medium', 'low'].includes(normalized) ? cap(normalized) : 'Medium'
}

export function sortTasksByPriorityAndDueDate(tasks) {
  const priorityOrder = { high: 0, medium: 1, low: 2 }
  const statusOrder = { 'in progress': 0, 'to do': 1, done: 2 }

  return [...tasks].sort((a, b) => {
    const doneDiff = Number(a.status === 'Done') - Number(b.status === 'Done')
    if (doneDiff !== 0) return doneDiff

    const priorityDiff =
      priorityOrder[normalizeTaskPriority(a.priority).toLowerCase()] -
      priorityOrder[normalizeTaskPriority(b.priority).toLowerCase()]
    if (priorityDiff !== 0) return priorityDiff

    const dateDiff = (a.due || '9999-12-31').localeCompare(b.due || '9999-12-31')
    if (dateDiff !== 0) return dateDiff

    return (statusOrder[(a.status || '').toLowerCase()] ?? 99) -
      (statusOrder[(b.status || '').toLowerCase()] ?? 99)
  })
}

export function parseLooseDate(raw) {
  const s = raw.trim().toLowerCase()
  if (s === 'today') return todayISO()
  if (s === 'tomorrow') return addCalendarDays(todayISO(), 1)
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s
  const parsed = new Date(s)
  if (!isNaN(parsed)) return dateKeyInManila(parsed)
  return null
}

function addCalendarDays(value, days) {
  const [year, month, day] = value.split('-').map(Number)
  const date = new Date(Date.UTC(year, month - 1, day + days))
  return date.toISOString().slice(0, 10)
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
    return normalizeTaskPriority(task.priority)
  }
  const statusCounts = { 'To do': 0, 'In progress': 0, Done: 0 }
  const byPriority = { High: 0, Medium: 0, Low: 0 }
  const bySubject = new Map()

  tasks.forEach((task) => {
    statusCounts[statusOf(task)]++
    byPriority[priorityOf(task)]++
    const subject = task.subject?.trim() || 'General'
    bySubject.set(subject, (bySubject.get(subject) || 0) + 1)
  })

  const completed = statusCounts.Done
  const openTasks = total - completed
  const completionDay = (value) => {
    if (typeof value !== 'string') return null
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value
    const completedAt = new Date(value)
    return Number.isNaN(completedAt.getTime()) ? null : dateKeyInManila(completedAt)
  }
  const todayKey = dateKeyInManila(now)
  const overdue = tasks.filter((task) =>
    statusOf(task) !== 'Done' && task.due && task.due < todayKey
  ).length

  const days = []
  for (let i = 6; i >= 0; i--) {
    days.push(addCalendarDays(todayKey, -i))
  }
  const weekly = days.map((day) => tasks.filter((task) =>
    statusOf(task) === 'Done' &&
    completionDay(task.completedOn) === day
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


