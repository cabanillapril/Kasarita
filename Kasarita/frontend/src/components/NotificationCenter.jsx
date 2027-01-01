import React, { useState } from 'react'
import {
  Bell,
  CalendarClock,
  Check,
  CheckCheck,
  CircleCheck,
  Timer,
  Trophy,
  X
} from 'lucide-react'
import { useApp } from '../context/store.jsx'

const TYPES = [
  { id: 'all', label: 'All' },
  { id: 'task', label: 'Tasks' },
  { id: 'reminder', label: 'Reminders' },
  { id: 'study', label: 'Study' },
  { id: 'reward', label: 'Rewards' }
]

const TYPE_DETAILS = {
  task: { label: 'Task', icon: CircleCheck },
  reminder: { label: 'Reminder', icon: CalendarClock },
  study: { label: 'Study', icon: Timer },
  reward: { label: 'Reward', icon: Trophy }
}

function notificationTime(timestamp) {
  const date = new Date(timestamp)
  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

export default function NotificationCenter() {
  const {
    notifications,
    markNotificationRead,
    markAllNotificationsRead,
    deleteNotification
  } = useApp()
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState('all')
  const unreadCount = notifications.filter((notification) => !notification.read).length
  const visibleNotifications = filter === 'all'
    ? notifications
    : notifications.filter((notification) => notification.type === filter)

  return (
    <div className="notification-center">
      <button
        className="notification-center-trigger"
        onClick={() => setOpen((isOpen) => !isOpen)}
        aria-label={`Notifications${unreadCount ? `, ${unreadCount} unread` : ''}`}
        aria-expanded={open}
        aria-haspopup="dialog"
      >
        <Bell size={20} aria-hidden="true" />
        {unreadCount > 0 && (
          <span className="notification-unread-count" aria-hidden="true">
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        )}
      </button>

      {open && (
        <section className="notification-panel" role="dialog" aria-label="Notifications">
          <header className="notification-panel-header">
            <div>
              <h2>Notifications</h2>
              <p>{unreadCount ? `${unreadCount} unread` : 'You’re all caught up'}</p>
            </div>
            <div className="notification-header-actions">
              {unreadCount > 0 && (
                <button
                  className="notification-icon-button"
                  onClick={markAllNotificationsRead}
                  aria-label="Mark all notifications as read"
                  title="Mark all as read"
                >
                  <CheckCheck size={17} />
                </button>
              )}
              <button
                className="notification-icon-button"
                onClick={() => setOpen(false)}
                aria-label="Close notifications"
              >
                <X size={18} />
              </button>
            </div>
          </header>

          <div className="notification-filters" role="group" aria-label="Filter notifications by type">
            {TYPES.map((type) => (
              <button
                key={type.id}
                className={`notification-filter${filter === type.id ? ' active' : ''}`}
                onClick={() => setFilter(type.id)}
                aria-pressed={filter === type.id}
              >
                {type.label}
              </button>
            ))}
          </div>

          <div className="notification-list" role="list">
            {visibleNotifications.length === 0 ? (
              <p className="notification-empty">
                {filter === 'all' ? 'No notifications yet.' : `No ${filter} notifications.`}
              </p>
            ) : (
              visibleNotifications.map((notification) => {
                const details = TYPE_DETAILS[notification.type] || { label: 'Update', icon: Bell }
                const TypeIcon = details.icon
                return (
                  <article
                    className={`notification-item${notification.read ? '' : ' unread'}`}
                    key={notification.id}
                    role="listitem"
                  >
                    <span className={`notification-type-icon notification-type-${notification.type || 'other'}`}>
                      <TypeIcon size={17} aria-hidden="true" />
                    </span>
                    <button
                      className="notification-item-content"
                      onClick={() => markNotificationRead(notification.id)}
                      aria-label={`${notification.read ? '' : 'Mark read: '}${notification.title}. ${notification.message}`}
                    >
                      <span className="notification-item-meta">
                        {details.label} · {notificationTime(notification.createdAt)}
                      </span>
                      <strong>{notification.title}</strong>
                      <span>{notification.message}</span>
                    </button>
                    {!notification.read && (
                      <button
                        className="notification-icon-button notification-read-button"
                        onClick={() => markNotificationRead(notification.id)}
                        aria-label={`Mark ${notification.title} as read`}
                        title="Mark as read"
                      >
                        <Check size={15} />
                      </button>
                    )}
                    <button
                      className="notification-icon-button notification-dismiss-button"
                      onClick={() => deleteNotification(notification.id)}
                      aria-label={`Dismiss ${notification.title}`}
                      title="Dismiss"
                    >
                      <X size={15} />
                    </button>
                  </article>
                )
              })
            )}
          </div>
          <p className="notification-delivery-note">
            Push reminders arrive when enabled; notification sound follows your device settings.
          </p>
        </section>
      )}
    </div>
  )
}
