import React, { useState } from 'react'
import { useApp } from '../context/store.jsx'

export default function Auth() {
  const { register, login } = useApp()
  const [mode, setMode] = useState('login')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const isLogin = mode === 'login'

  async function submit(e) {
    e.preventDefault()
    const result = await (isLogin ? login(email, password) : register(name, email, password))
    if (!result.ok) {
      setError(result.error)
      setSuccess('')
    } else {
      setError('')
      setSuccess(result.message || '')
    }
  }

  return (
    <div className="boot-wrap">
      <div className="boot-card">
        <div className="auth-brand">
          <div className="logo-icon">
            <img className="brand-mark" src="/kasarita_icon.png" alt="" aria-hidden="true" />
          </div>
          <div>
            <div className="brand-title">Kasarita</div>
            <div className="auth-brand-subtitle">Voice Companion</div>
          </div>
        </div>
        <h1 className="boot-title">{isLogin ? 'Welcome back' : 'Create your account'}</h1>
        <p className="boot-sub">
          {isLogin ? 'Sign in to sync tasks with your Kasarita device.' : 'Set up your profile before pairing your device.'}
        </p>
        <form className="authform" onSubmit={submit}>
          {!isLogin && (
            <label>
              Full name
              <input value={name} onChange={(e) => setName(e.target.value)} required placeholder="Juan Dela Cruz" />
            </label>
          )}
          <label>
            Email
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required placeholder="you@school.edu.ph" />
          </label>
          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={6}
              placeholder="At least 6 characters"
            />
          </label>
          <div className="form-error">{error}</div>
          <div className="form-success">{success}</div>
          <button type="submit" className="btn btn-accent">
            {isLogin ? 'Sign in' : 'Create account'}
          </button>
        </form>
        <div className="switch-line">
          {isLogin ? 'New to Kasarita? ' : 'Already have an account? '}
          <button
            onClick={() => {
              setMode(isLogin ? 'register' : 'login')
              setError('')
              setSuccess('')
            }}
          >
            {isLogin ? 'Create an account' : 'Sign in'}
          </button>
        </div>
      </div>
    </div>
  )
}
