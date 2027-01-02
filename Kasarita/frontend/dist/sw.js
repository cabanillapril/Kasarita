self.addEventListener('push', (event) => {
  if (!event.data) return

  const notification = event.data.json()
  event.waitUntil(self.registration.showNotification(notification.title || 'Kasarita', {
    body: notification.message || '',
    icon: '/kasarita_icon.png',
    badge: '/kasarita_icon.png',
    tag: notification.key || undefined,
    data: { url: notification.url || '/' },
    vibrate: [200, 100, 200],
    silent: false
  }))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const destination = new URL(event.notification.data?.url || '/', self.location.origin).href
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
    const existing = clients.find((client) => new URL(client.url).origin === self.location.origin)
    if (existing) {
      existing.navigate(destination)
      return existing.focus()
    }
    return self.clients.openWindow(destination)
  }))
})
