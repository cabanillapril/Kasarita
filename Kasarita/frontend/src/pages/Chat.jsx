import React, { useState, useRef, useEffect } from 'react'
import { useApp } from '../context/store.jsx'
import { Send, Info, User, Trash2, FileText } from 'lucide-react'
import Modal from '../components/Modal.jsx'
import VoiceNotes from './VoiceNotes.jsx'

export default function Chat() {
  const {
    currentUser,
    userData,
    sendWebChatMessage,
    clearChatMemory,
    deleteChatMessage
  } = useApp()
  const [input, setInput] = useState('')
  const [voiceNotesOpen, setVoiceNotesOpen] = useState(false)
  const [deletingMessageId, setDeletingMessageId] = useState('')
  const messagesEndRef = useRef(null)

  const messages = userData?.messages || []

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  function handleSend(e) {
    e.preventDefault()
    if (!input.trim()) return
    sendWebChatMessage(input)
    setInput('')
  }

  async function handleDeleteMessage(message) {
    if (!window.confirm('Delete this chat message?')) return
    setDeletingMessageId(message.id)
    try {
      await deleteChatMessage(message)
    } finally {
      setDeletingMessageId('')
    }
  }

  return (
    <div className="chat-page">
      <div className="page-header" style={{ marginBottom: 0, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div className="page-title-group">
          <h1 style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
            <img className="chat-title-logo" src="/kasarita_icon.png" alt="" aria-hidden="true" />
            Kasarita AI Companion
          </h1>
          <p className="page-subtitle">
            Converse with Kasarita
          </p>
        </div>
        <div className="chat-page-actions" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <button
            type="button"
            onClick={() => setVoiceNotesOpen(true)}
            className="btn btn-secondary"
            style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}
            title="View voice notes"
            aria-label="View voice notes"
            data-tour="chat-voice-notes"
          >
            <FileText size={18} />
            <span>Voice Notes</span>
          </button>
          <button
            onClick={clearChatMemory}
            className="btn btn-secondary"
            style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}
            title="Reset conversation context & clear history"
            disabled={!messages.length}
            data-tour="chat-clear-memory"
          >
            <Trash2 size={15} /> Clear Memory
          </button>
        </div>
      </div>

      <div className="chat-container">
        {/* Messages Stream */}
        <div className="chat-messages" data-tour="chat-messages">
          {messages.length === 0 ? (
            <div style={{ textAlign: 'center', margin: 'auto', color: 'var(--text-muted)' }}>
              <img
                className="chat-empty-logo"
                src="/kasarita_icon.png"
                alt=""
                aria-hidden="true"
              />
              <h3>Start a conversation with Kasarita</h3>
              <p style={{ fontSize: '0.9rem', marginTop: '0.4rem' }}>
                Press the physical button on your ESP32 to speak, or type a question or task below!
              </p>
            </div>
          ) : (
            messages.map((msg) => (
              <div key={msg.id} className={`chat-bubble ${msg.role}`}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', marginBottom: '0.25rem' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                    {msg.role === 'assistant' ? (
                      <span className="chat-sender-logo">
                        <span className="logo-icon chat-sender-logo-icon">
                          <img className="brand-mark" src="/kasarita_icon.png" alt="" aria-hidden="true" />
                        </span>
                        <span>Kasarita</span>
                      </span>
                    ) : (
                      <span className="chat-user-identity">
                        <span className="chat-user-avatar">
                          {userData?.profileImage
                            ? <img src={userData.profileImage} alt="" />
                            : <User size={14} aria-hidden="true" />}
                        </span>
                        <span>{currentUser?.name || 'You'}</span>
                      </span>
                    )}
                    <span style={{ fontSize: '0.7rem', color: 'rgba(255, 255, 255, 0.5)' }}>
                      {new Date(msg.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => handleDeleteMessage(msg)}
                    disabled={deletingMessageId === msg.id}
                    aria-label={`Delete ${msg.role === 'assistant' ? 'Kasarita' : 'your'} message`}
                    title="Delete message"
                    style={{
                      padding: '0.25rem',
                      color: msg.role === 'user' ? '#fff' : 'var(--text-muted)'
                    }}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
                <div>{msg.content}</div>
              </div>
            ))
          )}
          <div ref={messagesEndRef} />
        </div>

        <div className="chat-capability-note" role="note">
          <Info size={15} aria-hidden="true" />
          <span>
            Kasarita generates text replies only and may make mistakes because it’s an AI. Image generation isn’t available.
          </span>
        </div>

        {/* Chat Input Bar */}
        <form className="chat-input-bar" data-tour="chat-composer" onSubmit={handleSend}>
          <input
            type="text"
            className="chat-input"
            placeholder="Type a message..."
            aria-label="Type a message for Kasarita"
            value={input}
            onChange={(e) => setInput(e.target.value)}
          />
          <button type="submit" className="btn btn-primary">
            <Send size={16} /> Send
          </button>
        </form>
      </div>

      {voiceNotesOpen && (
        <Modal title="Voice Notes" onClose={() => setVoiceNotesOpen(false)}>
          <VoiceNotes />
        </Modal>
      )}
    </div>
  )
}

