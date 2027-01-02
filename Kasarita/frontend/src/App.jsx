import React, { Suspense, lazy, useEffect, useState } from 'react'
import { useApp } from './context/store.jsx'
import Sidebar from './components/Sidebar.jsx'
import NotificationCenter from './components/NotificationCenter.jsx'
import Modal from './components/Modal.jsx'
import TaskForm from './components/TaskForm.jsx'
import EventForm from './components/EventForm.jsx'
import Walkthrough, { ALL_WALKTHROUGH_STEPS, WALKTHROUGH_PAGES } from './components/Walkthrough.jsx'
import Auth from './pages/Auth.jsx'
import Dashboard from './pages/Dashboard.jsx'
import Tasks from './pages/Tasks.jsx'
import Chat from './pages/Chat.jsx'
import Study from './pages/Study.jsx'
import Progress from './pages/Progress.jsx'
import Settings from './pages/Settings.jsx'
import { Menu, X } from 'lucide-react'

const Analytics = lazy(() => import('./pages/Analytics.jsx'))

const PAGES = {
  dashboard: Dashboard,
  tasks: Tasks,
  chat: Chat,
  study: Study,
  progress: Progress,
  analytics: Analytics,
  settings: Settings
}

export default function App() {
  const { currentUser, userData, route, setRoute, modal, closeModal, toast } = useApp()
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [tour, setTour] = useState(null)

  useEffect(() => {
    if (!currentUser) {
      setTour(null)
      return
    }

    try {
      if (localStorage.getItem(`kasarita-walkthrough-v2:${currentUser.id}`) !== 'completed') {
        setRoute(ALL_WALKTHROUGH_STEPS[0].route)
        setTour({ steps: ALL_WALKTHROUGH_STEPS, index: 0, markComplete: true })
      }
    } catch (error) {
      console.warn('Kasarita: could not read walkthrough preference.', error)
      setRoute(ALL_WALKTHROUGH_STEPS[0].route)
      setTour({ steps: ALL_WALKTHROUGH_STEPS, index: 0, markComplete: true })
    }
  }, [currentUser?.id, setRoute])

  function closeTour() {
    if (currentUser && tour?.markComplete) {
      try {
        localStorage.setItem(`kasarita-walkthrough-v2:${currentUser.id}`, 'completed')
      } catch (error) {
        console.warn('Kasarita: could not save walkthrough preference.', error)
      }
    }
    setTour(null)
  }

  function startPageTour() {
    const steps = WALKTHROUGH_PAGES[route]
    if (!steps?.length) return
    setTour({ steps: steps.map((step) => ({ ...step, route })), index: 0, markComplete: false })
  }

  function moveTour(direction) {
    if (!tour) return
    const nextIndex = tour.index + direction
    if (nextIndex < 0) return
    if (nextIndex >= tour.steps.length) {
      closeTour()
      return
    }
    setRoute(tour.steps[nextIndex].route)
    setTour((currentTour) => ({ ...currentTour, index: nextIndex }))
  }

  if (!currentUser) return <Auth />

  const Page = PAGES[route] || Dashboard
  const initials = (currentUser?.name || 'S')
    .split(' ')
    .map((p) => p[0])
    .slice(0, 2)
    .join('')
    .toUpperCase()

  return (
    <div className="app-shell">
      {/* Mobile / Tablet Responsive Topbar */}
      <header className="mobile-topbar">
        <button
          className="hamburger-btn"
          onClick={() => setSidebarOpen((prev) => !prev)}
          aria-label="Toggle navigation menu"
        >
          {sidebarOpen ? <X size={22} /> : <Menu size={22} />}
        </button>

        <div className="mobile-brand" onClick={() => setRoute('dashboard')}>
          <div className="logo-icon small">
            <img className="brand-mark" src="/kasarita_icon.png" alt="" aria-hidden="true" />
          </div>
          <span className="brand-title-sm">Kasarita</span>
        </div>

        <div className="mobile-user-badge" onClick={() => setRoute('settings')}>
          <div className="user-avatar-sm">
            {userData?.profileImage
              ? <img className="user-avatar-image" src={userData.profileImage} alt="" />
              : initials}
          </div>
        </div>
      </header>

      {/* Backdrop overlay for mobile drawer */}
      <div
        className={`sidebar-overlay ${sidebarOpen ? 'open' : ''}`}
        onClick={() => setSidebarOpen(false)}
      />

      {/* Sidebar Navigation */}
      <Sidebar open={sidebarOpen} onClose={() => setSidebarOpen(false)} />
      <NotificationCenter />

      {/* Main Content Area */}
      <main className="main-content">
        <Suspense fallback={<div className="glass-card" role="status">Loading analytics...</div>}>
          <Page />
        </Suspense>
      </main>

      {modal.type === 'task' && (
        <Modal title={modal.payload ? 'Edit task' : 'New task'} onClose={closeModal}>
          <TaskForm existing={modal.payload} onDone={closeModal} />
        </Modal>
      )}
      {modal.type === 'event' && (
        <Modal title="New schedule entry" onClose={closeModal}>
          <EventForm onDone={closeModal} />
        </Modal>
      )}
      {modal.type === 'reminder' && (
        <Modal title={modal.payload ? 'Edit reminder' : 'New reminder'} onClose={closeModal}>
          <EventForm
            existing={modal.payload}
            defaultType="Reminder"
            onDone={closeModal}
          />
        </Modal>
      )}
      {tour && (
        <Walkthrough
          steps={tour.steps}
          stepIndex={tour.index}
          onBack={() => moveTour(-1)}
          onNext={() => moveTour(1)}
          onClose={closeTour}
        />
      )}
      {!tour && (
        <button
          className={`walkthrough-launcher${route === 'chat' ? ' walkthrough-launcher-chat' : ''}`}
          onClick={startPageTour}
          aria-label="Tour this page"
        >
          <span className="walkthrough-launcher-icon" aria-hidden="true">?</span>
          <span className="walkthrough-launcher-label">Tour this page</span>
        </button>
      )}

      <div className={`toast${toast ? ' show' : ''}`}>{toast}</div>
    </div>
  )
}
