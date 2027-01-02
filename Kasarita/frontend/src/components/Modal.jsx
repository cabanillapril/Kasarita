import React from 'react'
import { X } from 'lucide-react'

export default function Modal({ title, onClose, children }) {
  return (
    <div
      className="overlay"
      onKeyDown={(e) => {
        if (e.key === 'Escape') onClose()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '1rem' }}>
          <h3 id="modal-title" style={{ marginBottom: '1.35rem', fontSize: '1.45rem', letterSpacing: '-0.02em' }}>
            {title}
          </h3>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={onClose}
            aria-label={`Close ${title}`}
            title="Close"
            style={{ padding: '0.4rem', marginBottom: '1.35rem' }}
          >
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}
