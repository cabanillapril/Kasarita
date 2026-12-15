import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'

export const WALKTHROUGH_PAGES = {
  dashboard: [
    { target: 'dashboard-focus', title: 'Start a focus session', description: 'Jump straight into a 25-minute study session from here.' },
    { target: 'dashboard-level', title: 'Track your level and XP', description: 'Earn XP as you study and complete tasks. This bar shows how close you are to the next level.' },
    { target: 'dashboard-streak', title: 'Keep your study streak going', description: 'Check your consecutive study days and today’s task completion progress.' },
    { target: 'dashboard-priority-tasks', title: 'See today’s priority tasks', description: 'Review what needs attention today, mark work complete, or add a new task.' },
    { target: 'dashboard-quests', title: 'Complete daily quests', description: 'Finish these small goals to earn bonus XP.' },
    { target: 'dashboard-reminders', title: 'Keep reminders handy', description: 'Check upcoming reminders here and mark them done when you finish.' },
    { target: 'dashboard-funfact', title: 'Discover a computer science fact', description: 'Browse short facts and use the arrows or dots to change the current one.' },
    { target: 'dashboard-activity', title: 'Review your Kasarita activity', description: 'See recent messages from the web app and your connected voice companion.' }
  ],
  tasks: [
    { target: 'tasks-new', title: 'Create a task', description: 'Add a task here, then set its subject, priority, and due date.' },
    { target: 'tasks-progress', title: 'Track overall completion', description: 'See the completion rate across your saved tasks.' },
    { target: 'tasks-filters', title: 'Find the right task', description: 'Search tasks or filter by subject, status, and priority. You can also switch list and board views.' },
    { target: 'tasks-list', title: 'Update your task list', description: 'Mark tasks complete, edit their details, or remove tasks you no longer need.' }
  ],
  chat: [
    { target: 'chat-voice-notes', title: 'Open your voice notes', description: 'Review transcripts saved from your ESP32, download them, extract tasks, or create a study reviewer.' },
    { target: 'chat-clear-memory', title: 'Clear conversation memory', description: 'Clear saved conversation history and context. This control is disabled until a message exists.' },
    { target: 'chat-messages', title: 'Your conversation', description: 'Kasarita’s replies and messages from your ESP32 voice companion appear here.' },
    { target: 'chat-composer', title: 'Ask Kasarita', description: 'Type a question or task and press Send to start a conversation.' }
  ],
  study: [
    { target: 'study-stats', title: 'Review your study stats', description: 'See your total study time, streak, completed Pomodoros, and finished tasks.' },
    { target: 'study-timer', title: 'Start your focus timer', description: 'Start, pause, or reset your current study session from these controls.' },
    { target: 'study-subjects', title: 'Choose a subject', description: 'Select what you want to focus on. Your study time is tracked by subject.' },
    { target: 'study-duration', title: 'Choose a session length', description: 'Pick a quick burst, a Pomodoro, or a longer deep-work session.' },
    { target: 'study-subject-time', title: 'Compare time by subject', description: 'Review how your total study time is distributed across subjects.' }
  ],
  progress: [
    { target: 'progress-xp', title: 'Your learning progress', description: 'See your current level, XP, streak, achievements, and study time.' },
    { target: 'progress-achievements', title: 'Unlock achievements', description: 'Your achievements and milestones celebrate the progress you make over time.' },
    { target: 'progress-subject-time', title: 'Review study time', description: 'Compare how much time you have spent studying each subject.' },
    { target: 'progress-milestones', title: 'Track XP milestones', description: 'See which XP milestones you have reached and what is coming next.' },
    { target: 'progress-quests', title: 'Review your quest log', description: 'Check your daily quests and their XP rewards.' }
  ],
  analytics: [
    { target: 'analytics-stats', title: 'Task statistics', description: 'Get a quick summary of your tasks, completions, and current streak.' },
    { target: 'analytics-weekly', title: 'Weekly activity', description: 'This chart shows how many tasks you completed each day this week.' },
    { target: 'analytics-priority', title: 'Task breakdown', description: 'See how your tasks are distributed by status and priority.' },
    { target: 'analytics-subject', title: 'Subject breakdown', description: 'Compare how your saved tasks are distributed across subjects.' }
  ],
  settings: [
    { target: 'settings-profile', title: 'Your profile', description: 'Review the account you are currently using.' },
    { target: 'settings-device', title: 'Enroll your RFID card', description: 'Link an RFID card to your account so you can use it with your ESP32.' },
    { target: 'settings-preferences', title: 'Personalize the app', description: 'Choose your theme, configure alerts, and adjust voice settings.' },
    { target: 'settings-subjects', title: 'Manage your subjects', description: 'Add, rename, or remove the subjects available in your study timer.' },
    { target: 'settings-device-status', title: 'Check your connections', description: 'View the backend URL and test whether the backend and ESP32 are reachable.' },
    { target: 'settings-privacy', title: 'Manage your data', description: 'Export your local app data or clear it from this browser.' }
  ]
}

export const ALL_WALKTHROUGH_STEPS = Object.entries(WALKTHROUGH_PAGES).flatMap(([route, steps]) =>
  steps.map((step) => ({ ...step, route }))
)

const PAGE_LABELS = {
  dashboard: 'Dashboard',
  tasks: 'Tasks',
  chat: 'AI Companion',
  study: 'Study Focus',
  progress: 'Progress',
  analytics: 'Analytics',
  settings: 'Settings'
}

function getTargetRect(target) {
  const element = document.querySelector(`[data-tour="${target}"]`)
  if (!element) return null
  const rect = element.getBoundingClientRect()
  if (!rect.width || !rect.height) return null
  return { top: rect.top, left: rect.left, width: rect.width, height: rect.height }
}

export default function Walkthrough({ steps, stepIndex, onBack, onNext, onClose }) {
  const step = steps[stepIndex]
  const tooltipRef = useRef(null)
  const [targetRect, setTargetRect] = useState(null)
  const [tooltipPosition, setTooltipPosition] = useState({ top: 16, left: 16 })

  useEffect(() => {
    let observer
    let animationFrame
    let isMounted = true

    function findTarget() {
      const rect = getTargetRect(step.target)
      if (!rect) return false
      document.querySelector(`[data-tour="${step.target}"]`)?.scrollIntoView({
        behavior: 'smooth',
        block: 'center',
        inline: 'nearest'
      })
      animationFrame = window.requestAnimationFrame(() => {
        if (isMounted) setTargetRect(getTargetRect(step.target))
      })
      return true
    }

    if (!findTarget()) {
      observer = new MutationObserver(() => {
        if (findTarget()) observer.disconnect()
      })
      observer.observe(document.body, { childList: true, subtree: true })
    }

    function updatePosition() {
      const rect = getTargetRect(step.target)
      if (rect) setTargetRect(rect)
    }

    window.addEventListener('resize', updatePosition)
    window.addEventListener('scroll', updatePosition, true)
    return () => {
      isMounted = false
      observer?.disconnect()
      window.cancelAnimationFrame(animationFrame)
      window.removeEventListener('resize', updatePosition)
      window.removeEventListener('scroll', updatePosition, true)
    }
  }, [step.target])

  useLayoutEffect(() => {
    if (!targetRect || !tooltipRef.current) return
    const tooltip = tooltipRef.current.getBoundingClientRect()
    const gap = 14
    const margin = 16
    const left = Math.max(
      margin,
      Math.min(targetRect.left + targetRect.width / 2 - tooltip.width / 2, window.innerWidth - tooltip.width - margin)
    )
    const below = targetRect.top + targetRect.height + gap
    const top = below + tooltip.height <= window.innerHeight - margin
      ? below
      : Math.max(margin, targetRect.top - tooltip.height - gap)
    setTooltipPosition({ top, left })
  }, [targetRect, stepIndex])

  const pageStepIndex = steps.slice(0, stepIndex + 1).filter((item) => item.route === step.route).length
  const pageStepCount = steps.filter((item) => item.route === step.route).length

  return (
    <div className="walkthrough-layer">
      {targetRect ? (
        <>
          <div className="walkthrough-shade walkthrough-shade-top" style={{ height: Math.max(0, targetRect.top) }} />
          <div
            className="walkthrough-shade walkthrough-shade-left"
            style={{ top: targetRect.top, width: Math.max(0, targetRect.left), height: targetRect.height }}
          />
          <div
            className="walkthrough-shade walkthrough-shade-right"
            style={{
              top: targetRect.top,
              left: targetRect.left + targetRect.width,
              width: Math.max(0, window.innerWidth - targetRect.left - targetRect.width),
              height: targetRect.height
            }}
          />
          <div
            className="walkthrough-shade walkthrough-shade-bottom"
            style={{ top: targetRect.top + targetRect.height, height: Math.max(0, window.innerHeight - targetRect.top - targetRect.height) }}
          />
          <div
            className="walkthrough-spotlight"
            style={{
              top: targetRect.top - 4,
              left: targetRect.left - 4,
              width: targetRect.width + 8,
              height: targetRect.height + 8
            }}
          />
        </>
      ) : (
        <div className="walkthrough-shade walkthrough-shade-full" />
      )}
      <section
        ref={tooltipRef}
        className="walkthrough-tooltip"
        role="dialog"
        aria-modal="true"
        aria-labelledby="walkthrough-title"
        aria-describedby="walkthrough-description"
        style={{ top: tooltipPosition.top, left: tooltipPosition.left }}
      >
        <div className="walkthrough-tooltip-header">
          <span>{PAGE_LABELS[step.route]} · Step {pageStepIndex} of {pageStepCount}</span>
          <button className="walkthrough-close" onClick={onClose} aria-label="Close tour">
            <X size={18} />
          </button>
        </div>
        <h2 id="walkthrough-title">{step.title}</h2>
        <p id="walkthrough-description">{step.description}</p>
        <div className="walkthrough-progress" aria-label={`Tour step ${stepIndex + 1} of ${steps.length}`}>
          <span style={{ width: `${((stepIndex + 1) / steps.length) * 100}%` }} />
        </div>
        <div className="walkthrough-actions">
          <button className="btn btn-ghost walkthrough-skip" onClick={onClose}>
            Skip tour
          </button>
          <div className="walkthrough-navigation">
            <button className="btn btn-ghost" onClick={onBack} disabled={stepIndex === 0}>
              Back
            </button>
            <button className="btn btn-primary" onClick={onNext}>
              {stepIndex === steps.length - 1 ? 'Finish' : 'Next'}
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}
