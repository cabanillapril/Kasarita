import React, { useEffect, useState } from 'react'
import { RefreshCw, Wifi, WifiOff } from 'lucide-react'
import { useApp } from '../context/store.jsx'
import { fmtDateTime } from '../utils.js'

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'

export default function DeviceWidget() {
  const { authFetch, currentUser } = useApp()
  const [connected, setConnected] = useState(false)
  const [lastChecked, setLastChecked] = useState(null)
  const [checking, setChecking] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)

  useEffect(() => {
    let active = true

    async function refreshDeviceStatus() {
      setChecking(true)
      try {
        const response = await authFetch(`${API_BASE}/device/status`, {
          signal: AbortSignal.timeout(5000)
        })
        const payload = await response.json()
        if (!response.ok) throw new Error(payload.detail || 'Could not load ESP32 status.')
        if (active) {
          setConnected(Boolean(payload.connected))
          setLastChecked(new Date().toISOString())
        }
      } catch (error) {
        if (active) {
          setConnected(false)
          setLastChecked(new Date().toISOString())
          if (error.name !== 'AbortError' && error.name !== 'TimeoutError') {
            console.warn('Kasarita: could not check account device status.', error)
          }
        }
      } finally {
        if (active) setChecking(false)
      }
    }

    void refreshDeviceStatus()
    const interval = setInterval(refreshDeviceStatus, 15000)
    return () => {
      active = false
      clearInterval(interval)
    }
  }, [authFetch, currentUser?.id, refreshKey])

  return (
    <div className="device-widget">
      <div className="dw-row">
        <span className="dw-label">Kasarita device</span>
        {connected ? <Wifi size={14} /> : <WifiOff size={14} />}
      </div>
      <div className="dw-status">
        <span className={`dot ${connected ? 'on' : 'off'}`} />
        {connected ? 'Connected to your account' : 'Not connected — tap your RFID card'}
      </div>
      <div className="dw-sync">
        {lastChecked ? `Last checked ${fmtDateTime(lastChecked)}` : 'Checking device status…'}
      </div>
      <button className="dw-toggle" onClick={() => setRefreshKey((key) => key + 1)} disabled={checking}>
        <RefreshCw size={13} className={checking ? 'spin' : ''} />
        {checking ? 'Checking…' : 'Refresh status'}
      </button>
    </div>
  )
}
