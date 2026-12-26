import React, { useEffect, useRef, useState } from 'react'
import { useApp } from '../context/store.jsx'
import {
  Settings as SettingsIcon, User, Bell, Wifi, Cpu, Moon,
  Shield, Trash2, RefreshCw, ExternalLink, CheckCircle2,
  BookOpen, Pencil, Plus, Check, X
} from 'lucide-react'
import { DEFAULT_SUBJECT_NAMES } from '../subjectConfig.js'
import Modal from '../components/Modal.jsx'


const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'

function Section({ title, icon, children, tourId }) {
  return (
    <div className="glass-card settings-section" data-tour={tourId}>
      <h3 style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', marginBottom: '1.5rem', fontSize: '1.05rem' }}>
        <span style={{ color: 'var(--accent-violet)' }}>{icon}</span>
        {title}
      </h3>
      {children}
    </div>
  )
}

function SettingRow({ label, desc, children }) {
  return (
    <div className="setting-row">
      <div>
        <div style={{ fontWeight: '600', fontSize: '0.95rem' }}>{label}</div>
        {desc && <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)', marginTop: '0.2rem' }}>{desc}</div>}
      </div>
      <div>{children}</div>
    </div>
  )
}

function Toggle({ checked, onChange, id }) {
  return (
    <label className="toggle-switch" htmlFor={id}>
      <input id={id} type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="toggle-slider" />
    </label>
  )
}

function resizeProfileImage(file) {
  return new Promise((resolve, reject) => {
    const imageUrl = URL.createObjectURL(file)
    const image = new Image()
    const releaseImageUrl = () => URL.revokeObjectURL(imageUrl)

    image.onload = () => {
      try {
        const scale = Math.min(1, 256 / Math.max(image.naturalWidth, image.naturalHeight))
        const canvas = document.createElement('canvas')
        canvas.width = Math.max(1, Math.round(image.naturalWidth * scale))
        canvas.height = Math.max(1, Math.round(image.naturalHeight * scale))
        const context = canvas.getContext('2d')
        if (!context) throw new Error('Image processing is unavailable.')

        context.fillStyle = '#ffffff'
        context.fillRect(0, 0, canvas.width, canvas.height)
        context.drawImage(image, 0, 0, canvas.width, canvas.height)
        resolve(canvas.toDataURL('image/jpeg', 0.82))
      } catch (error) {
        reject(error)
      } finally {
        releaseImageUrl()
      }
    }

    image.onerror = () => {
      releaseImageUrl()
      reject(new Error('The selected file could not be opened as an image.'))
    }
    image.src = imageUrl
  })
}

export default function Settings() {
  const {
    currentUser,
    state,
    userData,
    authFetch,
    logout,
    showToast,
    setProfileImage,
    theme,
    setTheme,
    updateSubjects,
    enrollChip,
    notificationPreferences,
    setNotificationPreference
  } = useApp()
  const [deviceStatus, setDeviceStatus] = useState(state?.device || { connected: false })
  const [checking, setChecking] = useState(false)
  const [newSubject, setNewSubject] = useState('')
  const [editingSubject, setEditingSubject] = useState(null)
  const [subjectDraft, setSubjectDraft] = useState('')
  const [chipUid, setChipUid] = useState('')
  const [enrollingChip, setEnrollingChip] = useState(false)
  const [confirmLogout, setConfirmLogout] = useState(false)
  const [processingProfileImage, setProcessingProfileImage] = useState(false)
  const [speakerVolume, setSpeakerVolume] = useState(100)
  const [speakerVolumeStatus, setSpeakerVolumeStatus] = useState('Loading...')
  const [speakerVolumeError, setSpeakerVolumeError] = useState('')
  const [ttsVoice, setTtsVoice] = useState('en_US-hfc_female-medium.onnx')
  const [ttsRate, setTtsRate] = useState('normal')
  const [ttsVoices, setTtsVoices] = useState([])
  const profileImageInputRef = useRef(null)
  const volumeSaveTimerRef = useRef(null)
  const volumeRequestRef = useRef(0)
  const volumeSaveChainRef = useRef(Promise.resolve())

  const user = currentUser || { name: 'Student', email: 'student@email.com' }
  const subjects = Array.isArray(userData?.gamification?.subjects) && userData.gamification.subjects.length > 0
    ? userData.gamification.subjects
    : DEFAULT_SUBJECT_NAMES

  useEffect(() => {
    let active = true
    authFetch(`${API_BASE}/settings/audio`)
      .then(async (response) => {
        const payload = await response.json()
        if (!response.ok) throw new Error(payload.detail || 'Could not load speaker volume.')
        return payload
      })
      .then((payload) => {
        if (!active) return
        setSpeakerVolume(payload.speaker_volume ?? 100)
        setTtsVoice(payload.tts_voice || 'en_US-hfc_female-medium.onnx')
        setTtsRate(payload.tts_rate || 'normal')
        setTtsVoices(payload.tts_voices || [])
        setSpeakerVolumeStatus('Saved')
      })
      .catch((error) => {
        if (!active) return
        setSpeakerVolumeStatus('Unavailable')
        setSpeakerVolumeError(error.message)
      })
    return () => {
      active = false
      volumeRequestRef.current += 1
      clearTimeout(volumeSaveTimerRef.current)
    }
  }, [authFetch])

  function changeSpeakerVolume(value) {
    const nextVolume = Number(value)
    setSpeakerVolume(nextVolume)
    setSpeakerVolumeError('')
    setSpeakerVolumeStatus('Saving...')
    clearTimeout(volumeSaveTimerRef.current)
    const requestId = ++volumeRequestRef.current
    volumeSaveTimerRef.current = setTimeout(() => {
      volumeSaveChainRef.current = volumeSaveChainRef.current
        .catch(() => {})
        .then(async () => {
          if (requestId !== volumeRequestRef.current) return
          const response = await authFetch(`${API_BASE}/settings/audio`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ speaker_volume: nextVolume })
          })
          const payload = await response.json()
          if (!response.ok) throw new Error(payload.detail || 'Could not save speaker volume.')
          if (requestId === volumeRequestRef.current) setSpeakerVolumeStatus('Saved')
        })
        .catch((error) => {
          if (requestId !== volumeRequestRef.current) return
          setSpeakerVolumeStatus('Save failed')
          setSpeakerVolumeError(error.message)
        })
    }, 350)
  }

  function saveAudioSetting(field, value) {
    setSpeakerVolumeError('')
    setSpeakerVolumeStatus('Saving...')
    volumeSaveChainRef.current = volumeSaveChainRef.current
      .catch(() => {})
      .then(async () => {
        const response = await authFetch(`${API_BASE}/settings/audio`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ [field]: value })
        })
        const payload = await response.json()
        if (!response.ok) throw new Error(payload.detail || 'Could not save audio settings.')
        setSpeakerVolumeStatus('Saved')
      })
      .catch((error) => {
        setSpeakerVolumeStatus('Save failed')
        setSpeakerVolumeError(error.message)
      })
  }

  async function handleProfileImageChange(event) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return

    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
      showToast('Choose a JPG, PNG, or WebP image.')
      return
    }
    if (file.size > 5 * 1024 * 1024) {
      showToast('Choose an image smaller than 5 MB.')
      return
    }

    setProcessingProfileImage(true)
    try {
      const imageData = await resizeProfileImage(file)
      setProfileImage(imageData)
      showToast('Profile picture updated.')
    } catch (error) {
      console.warn('Kasarita: could not process profile picture.', error)
      showToast('Could not load that picture. Choose a valid JPG, PNG, or WebP image.')
    } finally {
      setProcessingProfileImage(false)
    }
  }

  function addSubject(event) {
    event.preventDefault()
    const name = newSubject.trim()
    if (!name) return
    if (subjects.some((subject) => subject.toLocaleLowerCase() === name.toLocaleLowerCase())) {
      showToast('A subject with that name already exists.')
      return
    }
    if (updateSubjects([...subjects, name])) {
      setNewSubject('')
      showToast(`Added subject: ${name}`)
    }
  }

  function saveSubjectEdit(event, oldName) {
    event.preventDefault()
    const name = subjectDraft.trim()
    if (!name) {
      showToast('Subject name cannot be empty.')
      return
    }
    if (subjects.some((subject) => subject !== oldName && subject.toLocaleLowerCase() === name.toLocaleLowerCase())) {
      showToast('A subject with that name already exists.')
      return
    }
    if (updateSubjects(subjects.map((subject) => subject === oldName ? name : subject), { [oldName]: name })) {
      setEditingSubject(null)
      setSubjectDraft('')
      showToast(`Renamed ${oldName} to ${name}. Study history was kept.`)
    }
  }

  function removeSubject(name) {
    if (subjects.length === 1) {
      showToast('Keep at least one subject in your focus list.')
      return
    }
    if (updateSubjects(subjects.filter((subject) => subject !== name))) {
      showToast(`${name} removed from focus choices. Study history remains in Progress.`)
    }
  }

  async function submitChipEnrollment(event) {
    event.preventDefault()
    if (!chipUid.trim()) return
    setEnrollingChip(true)
    try {
      await enrollChip(chipUid)
      setChipUid('')
      showToast('RFID card enrolled successfully.')
    } catch (error) {
      showToast(error.message || 'Could not enroll RFID card.')
    } finally {
      setEnrollingChip(false)
    }
  }

  async function checkBackendConnection() {
    setChecking(true)
    try {
      const res = await fetch(`${API_BASE}/tasks`, { signal: AbortSignal.timeout(5000) })
      if (res.ok) {
        showToast('Backend connected successfully!')
        setDeviceStatus((d) => ({ ...d, backendOk: true }))
      } else {
        showToast('Backend responded with an error.')
      }
    } catch {
      showToast('Cannot reach backend. Check that it is running.')
    } finally {
      setChecking(false)
    }
  }

  async function checkDeviceConnection() {
    setChecking(true)
    try {
      const res = await fetch(`${API_BASE}/device/status`, { signal: AbortSignal.timeout(5000) })
      if (res.ok) {
        const data = await res.json()
        setDeviceStatus((d) => ({ ...d, connected: data.connected }))
        showToast(data.connected ? 'ESP32 device online!' : 'ESP32 device not detected.')
      } else {
        showToast('Could not reach device status endpoint.')
      }
    } catch {
      showToast('Device status endpoint not available yet.')
    } finally {
      setChecking(false)
    }
  }

  function clearAllData() {
    if (!window.confirm('This will clear all local data including tasks, messages, and XP. Are you sure?')) return
    localStorage.clear()
    window.location.reload()
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
      {/* Header */}
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-title-group">
          <h1 style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
            <SettingsIcon color="var(--accent-violet)" /> Settings
          </h1>
          <p className="page-subtitle">Manage your profile, preferences, and device connections.</p>
        </div>
      </div>

      {/* Profile Section */}
      <Section title="Student Profile" icon={<User size={18} />} tourId="settings-profile">
        <div className="profile-picture-setting">
          <div className="user-avatar" style={{ width: '64px', height: '64px', fontSize: '1.6rem', borderRadius: '50%', background: 'var(--gradient-xp)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'white', fontWeight: '800' }}>
            {userData?.profileImage
              ? <img className="user-avatar-image" src={userData.profileImage} alt="" />
              : user.name?.charAt(0).toUpperCase()}
          </div>
          <div className="profile-picture-details">
            <div style={{ fontWeight: '700', fontSize: '1.2rem' }}>{user.name}</div>
            <div style={{ color: 'var(--text-muted)', fontSize: '0.9rem' }}>{user.email}</div>
            <div style={{ color: 'var(--accent-amber)', fontSize: '0.8rem', fontWeight: '600', marginTop: '0.2rem' }}>🎓 Student Account</div>
            <div className="profile-picture-actions">
              <input
                ref={profileImageInputRef}
                type="file"
                accept="image/jpeg,image/png,image/webp"
                onChange={handleProfileImageChange}
                hidden
              />
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => profileImageInputRef.current?.click()}
                disabled={processingProfileImage}
              >
                <User size={14} />
                {processingProfileImage ? 'Processing...' : userData?.profileImage ? 'Change picture' : 'Add picture'}
              </button>
              {userData?.profileImage && (
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => {
                    setProfileImage(null)
                    showToast('Profile picture removed.')
                  }}
                  disabled={processingProfileImage}
                >
                  Remove picture
                </button>
              )}
            </div>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <button className="btn btn-ghost" id="logout-btn" onClick={() => setConfirmLogout(true)} style={{ fontSize: '0.85rem', color: 'var(--accent-rose)' }}>
            Sign Out
          </button>
        </div>
      </Section>
      {confirmLogout && (
        <Modal title="Sign out?" onClose={() => setConfirmLogout(false)}>
          <p className="confirm-copy">Are you sure you want to sign out of Kasarita?</p>
          <div className="confirm-actions">
            <button className="btn btn-ghost" onClick={() => setConfirmLogout(false)}>Cancel</button>
            <button className="btn btn-accent" onClick={logout}>Sign out</button>
          </div>
        </Modal>
      )}

      <Section title="RFID Card" icon={<Shield size={18} />} tourId="settings-device">
        <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem', marginBottom: '1rem' }}>
          Scan the card with the ESP32 and copy its UID from the serial monitor.
        </p>
        <form onSubmit={submitChipEnrollment} style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          <input
            value={chipUid}
            onChange={(event) => setChipUid(event.target.value)}
            placeholder="Example: A1B2C3D4"
            minLength={4}
            maxLength={32}
            required
            style={{ flex: '1 1 220px' }}
          />
          <button type="submit" className="btn btn-accent" disabled={enrollingChip}>
            {enrollingChip ? 'Enrolling...' : 'Enroll card'}
          </button>
        </form>
      </Section>

      <Section title="Preferences, Notifications & Audio" icon={<Bell size={18} />} tourId="settings-preferences">
        <div className="settings-controls-grid">
          <div className="settings-control-group">
            <h4>App Preferences</h4>
            <SettingRow label="Dark Mode" desc="Use a darker color palette">
              <Toggle id="dark-mode-toggle" checked={theme === 'dark'} onChange={(enabled) => setTheme(enabled ? 'dark' : 'light')} />
            </SettingRow>
            <SettingRow label="Notifications" desc="Task reminders and alerts">
              <Toggle
                id="notif-toggle"
                checked={notificationPreferences.enabled}
                onChange={(enabled) => setNotificationPreference('enabled', enabled)}
              />
            </SettingRow>
          </div>

          <div className="settings-control-group">
            <h4>Voice Controls</h4>
            <SettingRow label="Voice Volume" desc="Set the spoken reply volume on your ESP32 speaker">
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                <input
                  aria-label="ESP32 speaker volume"
                  id="speaker-volume"
                  type="range"
                  min="0"
                  max="100"
                  step="5"
                  value={speakerVolume}
                  disabled={speakerVolumeStatus === 'Loading...' || speakerVolumeStatus === 'Unavailable'}
                  onChange={(event) => changeSpeakerVolume(event.target.value)}
                  style={{
                    width: '130px',
                    '--range-progress': `${speakerVolume}%`
                  }}
                />
                <span style={{ minWidth: '3rem', fontVariantNumeric: 'tabular-nums' }}>{speakerVolume}%</span>
              </div>
            </SettingRow>
            <SettingRow label="Assistant Voice">
              <select
                aria-label="Assistant voice"
                value={ttsVoice}
                disabled={
                  speakerVolumeStatus === 'Loading...' ||
                  speakerVolumeStatus === 'Unavailable' ||
                  ttsVoices.length === 0
                }
                onChange={(event) => {
                  const voice = event.target.value
                  setTtsVoice(voice)
                  saveAudioSetting('tts_voice', voice)
                }}
              >
                {ttsVoices.map((voice) => (
                  <option key={voice.id} value={voice.id} disabled={!voice.available}>
                    {voice.label}
                  </option>
                ))}
              </select>
            </SettingRow>
            {ttsVoice.startsWith('azure:') && (
              <SettingRow label="Speaking Speed" desc="Azure online voices only">
                <select
                  aria-label="Speaking speed"
                  value={ttsRate}
                  disabled={
                    speakerVolumeStatus === 'Loading...' ||
                    speakerVolumeStatus === 'Unavailable'
                  }
                  onChange={(event) => {
                    const rate = event.target.value
                    setTtsRate(rate)
                    saveAudioSetting('tts_rate', rate)
                  }}
                >
                  <option value="slow">Slow</option>
                  <option value="normal">Normal</option>
                  <option value="fast">Fast</option>
                </select>
              </SettingRow>
            )}
            <div aria-live="polite" style={{ minHeight: '1.2rem', fontSize: '0.78rem', color: speakerVolumeError ? 'var(--accent-rose)' : 'var(--text-muted)' }}>
              {speakerVolumeError || speakerVolumeStatus}
            </div>
          </div>

          <div className="settings-control-group">
            <h4>Notification Types</h4>
            <SettingRow label="Task Due Reminders" desc="Notify once when a task reaches its due date">
              <Toggle
                id="remind-task-toggle"
                checked={notificationPreferences.task}
                onChange={(enabled) => setNotificationPreference('task', enabled)}
              />
            </SettingRow>
            <SettingRow label="Scheduled Reminders" desc="Notify when a saved reminder is due">
              <Toggle
                id="remind-scheduled-toggle"
                checked={notificationPreferences.reminder}
                onChange={(enabled) => setNotificationPreference('reminder', enabled)}
              />
            </SettingRow>
            <SettingRow label="Study Session Alerts" desc="Notify when a focus session finishes">
              <Toggle
                id="remind-study-toggle"
                checked={notificationPreferences.study}
                onChange={(enabled) => setNotificationPreference('study', enabled)}
              />
            </SettingRow>
            <SettingRow label="XP & Reward Alerts" desc="Notify about level-ups and completed quests">
              <Toggle
                id="remind-reward-toggle"
                checked={notificationPreferences.reward}
                onChange={(enabled) => setNotificationPreference('reward', enabled)}
              />
            </SettingRow>
          </div>
        </div>
      </Section>

      <Section title="Subjects" icon={<BookOpen size={18} />} tourId="settings-subjects">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {subjects.map((subject) => (
            <div key={subject} className="setting-row" style={{ gap: '0.75rem' }}>
              {editingSubject === subject ? (
                <form
                  onSubmit={(event) => saveSubjectEdit(event, subject)}
                  style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flex: 1 }}
                >
                  <input
                    className="chat-input"
                    aria-label={`Rename ${subject}`}
                    value={subjectDraft}
                    onChange={(event) => setSubjectDraft(event.target.value)}
                    autoFocus
                    maxLength={40}
                  />
                  <button className="btn btn-ghost" type="submit" aria-label="Save subject name" title="Save">
                    <Check size={16} />
                  </button>
                  <button
                    className="btn btn-ghost"
                    type="button"
                    aria-label="Cancel subject rename"
                    title="Cancel"
                    onClick={() => setEditingSubject(null)}
                  >
                    <X size={16} />
                  </button>
                </form>
              ) : (
                <>
                  <div style={{ fontWeight: '600', flex: 1 }}>{subject}</div>
                  <button
                    className="btn btn-ghost"
                    type="button"
                    aria-label={`Edit ${subject}`}
                    title={`Edit ${subject}`}
                    onClick={() => {
                      setEditingSubject(subject)
                      setSubjectDraft(subject)
                    }}
                  >
                    <Pencil size={15} />
                  </button>
                  <button
                    className="btn btn-ghost"
                    type="button"
                    aria-label={`Remove ${subject}`}
                    title={`Remove ${subject}`}
                    disabled={subjects.length === 1}
                    onClick={() => removeSubject(subject)}
                    style={{ color: 'var(--accent-rose)' }}
                  >
                    <Trash2 size={15} />
                  </button>
                </>
              )}
            </div>
          ))}
        </div>
        <form onSubmit={addSubject} style={{ display: 'flex', gap: '0.75rem', marginTop: '1rem' }}>
          <input
            className="chat-input"
            aria-label="New subject name"
            placeholder="Add a subject"
            value={newSubject}
            onChange={(event) => setNewSubject(event.target.value)}
            maxLength={40}
          />
          <button className="btn btn-primary" type="submit" disabled={!newSubject.trim()}>
            <Plus size={16} /> Add
          </button>
        </form>
      </Section>

      <div className="grid-2">
        {/* Backend Connection */}
        <Section title="Backend & API" icon={<Wifi size={18} />} tourId="settings-device-status">
          <div style={{ padding: '1rem', background: 'rgba(15,23,42,0.5)', borderRadius: 'var(--radius-md)', border: '1px solid var(--border-card)', marginBottom: '1rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div style={{ fontSize: '0.85rem', color: 'var(--text-muted)' }}>Backend URL</div>
              <a href={API_BASE} target="_blank" rel="noreferrer" style={{ fontSize: '0.8rem', color: 'var(--accent-cyan)', display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                <ExternalLink size={12} /> Open
              </a>
            </div>
            <div style={{ fontWeight: '600', fontSize: '0.9rem', marginTop: '0.25rem', fontFamily: 'monospace', color: 'var(--accent-violet)' }}>
              {API_BASE}
            </div>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            <button
              id="check-backend-btn"
              className="btn btn-ghost"
              onClick={checkBackendConnection}
              disabled={checking}
              style={{ width: '100%', justifyContent: 'center' }}
            >
              {checking ? <RefreshCw size={16} className="spin" /> : <CheckCircle2 size={16} />}
              Test Backend Connection
            </button>
            <button
              id="check-device-btn"
              className="btn btn-ghost"
              onClick={checkDeviceConnection}
              disabled={checking}
              style={{ width: '100%', justifyContent: 'center' }}
            >
              <Cpu size={16} /> Test ESP32 Device Status
            </button>
          </div>
        </Section>

        {/* Danger Zone */}
        <Section title="Data & Privacy" icon={<Shield size={18} />} tourId="settings-privacy">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            <div style={{ padding: '0.85rem 1rem', background: 'var(--bg-card)', border: '1px solid var(--border-card)', borderRadius: 'var(--radius-md)', fontSize: '0.85rem', color: 'var(--text-muted)' }}>
              Your information is securely protected.
            </div>
            <button
              id="export-data-btn"
              className="btn btn-ghost"
              style={{ width: '100%', justifyContent: 'center', fontSize: '0.85rem' }}
              onClick={() => {
                const data = localStorage.getItem('kasarita_state_v3') || '{}'
                const blob = new Blob([data], { type: 'application/json' })
                const url = URL.createObjectURL(blob)
                const a = document.createElement('a')
                a.href = url
                a.download = 'kasarita_backup.json'
                a.click()
                URL.revokeObjectURL(url)
                showToast('Data exported successfully!')
              }}
            >
              Export My Data (JSON)
            </button>
            <button
              id="clear-data-btn"
              className="btn btn-ghost"
              style={{ width: '100%', justifyContent: 'center', fontSize: '0.85rem', color: 'var(--accent-rose)', borderColor: 'rgba(244,63,94,0.25)' }}
              onClick={clearAllData}
            >
              <Trash2 size={14} /> Clear All Local Data
            </button>
          </div>
        </Section>
      </div>

      {/* About Card */}
      <div className="glass-card" style={{ textAlign: 'center', padding: '2rem' }}>
        <div style={{ fontSize: '2rem', marginBottom: '0.5rem' }}>🎓</div>
        <div style={{ fontWeight: '700', fontSize: '1.1rem', marginBottom: '0.25rem' }}>Kasarita v1.0</div>
        <div style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
          MCP-enabled ESP32-S3 voice-driven student productivity system.
        </div>
        <div style={{ display: 'flex', justifyContent: 'center', gap: '1.5rem', marginTop: '1rem', fontSize: '0.8rem', color: 'var(--text-dim)' }}>
          <span>ESP32-S3 Firmware</span>
          <span>·</span>
          <span>FastAPI Backend</span>
          <span>·</span>
          <span>Groq AI</span>
          <span>·</span>
          <span>React Frontend</span>
        </div>
      </div>
    </div>
  )
}
