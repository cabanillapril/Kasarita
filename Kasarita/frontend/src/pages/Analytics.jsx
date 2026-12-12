import React, { useMemo } from 'react'
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from 'recharts'
import { useApp } from '../context/store.jsx'
import { computeStats } from '../utils.js'

const PRIORITY_COLORS = {
  High: '#FF5D5D',
  Medium: '#FFB020',
  Low: '#00B8A9',
  Normal: '#818CF8',
  Other: '#94A3B8'
}
const STATUS_COLORS = { 'To do': '#818CF8', 'In progress': '#FFB020', Done: '#00C2A8' }

export default function Analytics() {
  const { currentUser, userData } = useApp()
  const tasks = userData?.tasks || []
  const stats = useMemo(() => computeStats(tasks), [tasks])
  const displayName = currentUser?.name || currentUser?.email || 'your account'

  const weeklyData = stats.days.map((d, i) => ({
    day: new Date(d + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short' }),
    completed: stats.weekly[i]
  }))
  const priorityData = Object.entries(stats.byPriority).map(([name, value]) => ({
    name,
    value,
    color: PRIORITY_COLORS[name]
  }))
  const statusData = stats.byStatus.map((item) => ({
    ...item,
    color: STATUS_COLORS[item.name]
  }))
  const subjectData = stats.bySubject.length > 6
    ? [
        ...stats.bySubject.slice(0, 6),
        { name: 'Other subjects', value: stats.bySubject.slice(6).reduce((sum, subject) => sum + subject.value, 0) }
      ]
    : stats.bySubject

  return (
    <div className="analytics-page">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-title-group">
          <h1>Task Analytics</h1>
          <p className="page-subtitle">
            Personal task insights for {displayName}, based only on this account’s saved tasks.
          </p>
        </div>
      </div>

      <div className="analytics-stat-strip" data-tour="analytics-stats">
        <StatCard num={stats.total} label="Your tasks" detail="Saved to this account" tone="indigo" />
        <StatCard num={stats.completed} label="Completed" detail="Tasks marked done" tone="emerald" />
        <StatCard num={stats.openTasks} label="Open tasks" detail="To do or in progress" tone="violet" />
        <StatCard num={stats.overdue} label="Overdue" detail="Open tasks past their due date" tone="amber" />
        <StatCard num={`${stats.rate}%`} label="Completion rate" detail="Completed out of total" tone="emerald" />
        <StatCard num={stats.streak} label="Completion streak" detail="Consecutive days ending today" tone="amber" />
      </div>

      <div className="analytics-report">
        <section className="analytics-section analytics-weekly-section" data-tour="analytics-weekly">
          <div className="analytics-section-heading">
            <div>
              <span className="analytics-eyebrow">WEEKLY ACTIVITY</span>
              <h2>Completed this week</h2>
              <p>Daily completions recorded for this account</p>
            </div>
          </div>
          {stats.weekly.some((count) => count > 0) ? (
            <div className="analytics-chart analytics-weekly-chart">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={weeklyData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.08)" vertical={false} />
                  <XAxis dataKey="day" stroke="var(--text-muted)" fontSize={12} tickLine={false} axisLine={false} />
                  <YAxis allowDecimals={false} stroke="var(--text-muted)" fontSize={12} tickLine={false} axisLine={false} />
                  <Tooltip contentStyle={{ background: 'var(--bg-card)', border: '1px solid var(--border-card)', borderRadius: '8px' }} />
                  <Bar dataKey="completed" name="Completed tasks" fill="#00C2A8" radius={[5, 5, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <div className="analytics-empty">No task completions have been recorded in the last seven days.</div>
          )}
        </section>

        <section className="analytics-section analytics-breakdown-section" data-tour="analytics-priority">
          <div className="analytics-section-heading">
            <div>
              <span className="analytics-eyebrow">TASK MIX</span>
              <h2>Where things stand</h2>
              <p>A quick view of your tasks by status and priority</p>
            </div>
          </div>
          <DistributionList title="By status" items={statusData} total={stats.total} />
          <DistributionList title="By priority" items={priorityData} total={stats.total} />
        </section>

        <section className="analytics-section analytics-subject-section">
          <div className="analytics-section-heading">
            <div>
              <span className="analytics-eyebrow">SUBJECTS</span>
              <h2>Where you spend your effort</h2>
              <p>Your saved tasks grouped by subject</p>
            </div>
          </div>
          {subjectData.length > 0 ? (
            <div className="analytics-chart analytics-subject-chart">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={subjectData} layout="vertical" margin={{ left: 12, right: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.08)" horizontal={false} />
                  <XAxis type="number" allowDecimals={false} stroke="var(--text-muted)" fontSize={12} tickLine={false} axisLine={false} />
                  <YAxis type="category" dataKey="name" width={100} stroke="var(--text-muted)" fontSize={12} tickLine={false} axisLine={false} />
                  <Tooltip contentStyle={{ background: 'var(--bg-card)', border: '1px solid var(--border-card)', borderRadius: '8px' }} />
                  <Bar dataKey="value" name="Tasks" fill="#818CF8" radius={[0, 5, 5, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <div className="analytics-empty analytics-subject-empty">Add tasks to see your subject breakdown.</div>
          )}
        </section>
      </div>
    </div>
  )
}

function DistributionList({ title, items, total }) {
  return (
    <div className="analytics-distribution">
      <h3>{title}</h3>
      {total === 0 ? (
        <p className="analytics-distribution-empty">Add tasks to see this breakdown.</p>
      ) : (
        <div className="analytics-distribution-list">
          {items.map((item) => (
            <div className="analytics-distribution-item" key={item.name}>
              <div className="analytics-distribution-label">
                <span className="analytics-distribution-name">
                  <span className="analytics-distribution-dot" style={{ backgroundColor: item.color }} />
                  {item.name}
                </span>
                <strong>{item.value}</strong>
              </div>
              <div className="analytics-distribution-track">
                <span
                  className="analytics-distribution-fill"
                  style={{
                    width: `${Math.round((item.value / total) * 100)}%`,
                    backgroundColor: item.color
                  }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function StatCard({ num, label, detail, tone }) {
  return (
    <div className={`stat-card stat-card-${tone}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-num">{num}</div>
      <div className="stat-detail">{detail}</div>
    </div>
  )
}
