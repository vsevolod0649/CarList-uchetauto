self.addEventListener('push', event => {
  const data = event.data ? event.data.json() : {};
  event.waitUntil(self.registration.showNotification(data.title || 'CarList - Учет Авто', {
    body: data.body || 'Пора проверить автомобиль', tag: data.tag || 'reminder', data: {url: '/'}
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(clients.matchAll({type:'window',includeUncontrolled:true}).then(async windows => {
    for (const window of windows) if (new URL(window.url).origin === self.location.origin) return window.focus();
    return clients.openWindow('/');
  }));
});
