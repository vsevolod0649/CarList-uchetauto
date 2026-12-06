function subscribed() {
  return Boolean(account?.is_admin || (account?.expires && Date.parse(account.expires) > Date.now()));
}

function goToView(next) {
  view = next;
  closeMenu();
  render();
}

function offer(title = 'Подписка') {
  if (account?.is_admin) return '<article class="panel membership"><h2>Подписка</h2><p>Бессрочная подписка администратора активна.</p></article>';
  return `<article class="panel membership"><h2>${esc(title)}</h2>
    <p>Статистика, автоматический расчёт и напоминания.</p>
    <strong>129 ₽ <small>за 30 дней</small></strong>
    ${subscribed() ? `<p>Доступ до ${new Date(account.expires).toLocaleString('ru-RU')}.</p>` : ''}
    <button class="primary" onclick="pay(this)">${subscribed() ? 'Продлить' : 'Оформить'} через ЮKassa</button>
  </article>`;
}

async function pay(button) {
  button.disabled = true;
  try {
    const result = await api('/subscription/checkout', 'POST');
    if (result.status === 'pending' && result.url) return location.assign(result.url);
    if (result.status === 'succeeded') {
      toast('Оплата подтверждена');
      await boot();
    } else {
      toast('Платёж не завершён. Можно повторить оплату.');
    }
  } catch (e) { toast(e.message); }
  finally { button.disabled = false; }
}

async function checkPayment() {
  try {
    const result = await api('/subscription/status');
    if (result.status === 'succeeded') await boot();
  } catch (e) { toast(e.message); }
}

function showAccountPage() {
  const content = $('#content');
  if (view === 'subscription' || (!subscribed() && view === 'reminders')) {
    content.innerHTML = offer(view === 'subscription' ? 'Подписка' : $('#breadcrumb').textContent + ' по подписке');
    return true;
  }
  if (view === 'admin') {
    if (!account.is_admin) { goToView('support'); return true; }
    content.innerHTML = `<div class="settings-grid"><article class="panel"><h2>Администраторы</h2>
      <form id="roles"><label>Номер телефона<input name="phone" type="tel" required placeholder="+7…"></label>
      <button class="secondary">Назначить</button></form><div id="roles-list"></div></article>
      <article class="panel"><h2>Чаты поддержки</h2>
      <div class="chat-tabs" role="group" aria-label="Статус чатов">
        <button class="secondary" data-inbox="unread" aria-pressed="true">Непрочитанные</button>
        <button class="secondary" data-inbox="read" aria-pressed="false">Прочитанные</button>
      </div><div id="threads"></div></article></div>
      <div id="admin-chat"></div>
      <article class="panel"><h2>Аккаунты пользователей</h2>
        <form id="account-actions">
          <label>Исходный аккаунт<input id="account-source" type="search" placeholder="Телефон или часть номера, от 3 цифр" autocomplete="off"></label><div id="account-source-results" aria-live="polite"></div>
          <label>Куда перенести данные<input id="account-target" type="search" placeholder="Телефон или часть номера, от 3 цифр" autocomplete="off"></label><div id="account-target-results" aria-live="polite"></div>
          <p>В гараж получателя добавятся автомобили со всей историей, фотографии и переписка с поддержкой. Платежи перейдут получателю, остатки подписок сложатся. Оба аккаунта сохранят свои номера, права и устройства.</p>
          <button type="button" class="secondary" id="transfer-account" disabled>Перенести данные</button>
          <button type="button" class="secondary" id="delete-account" disabled>Удалить исходный аккаунт</button>
        </form></article>`;
    loadAccountActions();
    const tabs = content.querySelectorAll('[data-inbox]');
    for (const tab of tabs) tab.onclick = () => {
      if (tab.getAttribute('aria-pressed') === 'true') return;
      for (const item of tabs) item.setAttribute('aria-pressed', String(item === tab));
      $('#admin-chat').replaceChildren();
      $('#threads').replaceChildren();
      loadInbox();
    };
    $('#roles').onsubmit = e => {
      e.preventDefault();
      changeRole(e.target.phone.value, 'PUT');
    };
    loadInbox();
    return true;
  }
  if (view === 'support') { showChat(content, '/support', 'Техническая поддержка'); return true; }
  return false;
}

async function changeRole(phone, method) {
  try {
    await api('/admin/roles', method, {phone});
    account = await api('/me');
    render();
  } catch (e) { toast(e.message); }
}

async function loadAccountActions() {
  const form = $('#account-actions');
  const source = $('#account-source'), target = $('#account-target');
  const transfer = $('#transfer-account'), remove = $('#delete-account');
  try {
    const info = await api('/admin/accounts');
    if (!form.isConnected) return;
    const selected = new Map();
    let busy = false;
    function update() {
      const from = selected.get(source), to = selected.get(target);
      const own = from?.id_user === info.current;
      const owner = from && '+7' + from.phone.slice(-10) === info.owner;
      remove.disabled = busy || !from || own || info.permanent_admins.includes('+7' + from.phone.slice(-10));
      transfer.disabled = busy || !from || !to || from.id_user === to.id_user || (owner && !own);
    }
    form.onsubmit = e => e.preventDefault();
    for (const input of [source, target]) {
      const results = $('#' + input.id + '-results');
      let timer, version = 0;
      input.oninput = () => {
        clearTimeout(timer);
        const request = ++version;
        selected.delete(input);
        update();
        results.replaceChildren();
        if (input.value.replace(/\D/g, '').length < 3) {
          results.textContent = 'Введите минимум 3 цифры номера.';
          return;
        }
        results.textContent = 'Поиск…';
        timer = setTimeout(async () => {
          try {
            const found = await api('/admin/accounts?search=' + encodeURIComponent(input.value));
            if (!form.isConnected || request !== version) return;
            results.replaceChildren();
            if (!found.accounts.length) results.textContent = 'Аккаунты не найдены.';
            for (const user of found.accounts) {
              const button = document.createElement('button');
              button.type = 'button';
              button.className = 'secondary';
              button.textContent = user.phone + ' (№' + user.id_user + ')';
              button.disabled = busy;
              button.onclick = () => {
                selected.set(input, user);
                input.value = user.phone;
                results.textContent = 'Выбран аккаунт №' + user.id_user;
                update();
              };
              results.append(button);
            }
            if (found.more) {
              const hint = document.createElement('p');
              hint.textContent = 'Показаны первые 20 совпадений. Уточните номер.';
              results.append(hint);
            }
          } catch (e) {
            if (form.isConnected && request === version) results.textContent = e.message;
          }
        }, 300);
      };
    }
    async function submit(deleting) {
      const from = selected.get(source).phone;
      const question = deleting
        ? `Удалить аккаунт ${from} со всеми его данными? Восстановить их через приложение невозможно.`
        : `Перенести данные из аккаунта ${from} в аккаунт ${selected.get(target).phone}?`;
      if (!confirm(question)) return;
      const path = '/admin/accounts/' + selected.get(source).id_user;
      const destination = selected.get(target)?.id_user;
      busy = true;
      for (const control of form.elements) control.disabled = true;
      try {
        await api(deleting ? path : path + '/transfer/' + destination, deleting ? 'DELETE' : 'POST');
        toast(deleting ? 'Аккаунт удалён' : 'Данные перенесены');
        await boot();
      } catch (e) { toast(e.message); }
      finally {
        busy = false;
        for (const control of form.elements) control.disabled = false;
        update();
      }
    }
    transfer.onclick = () => submit(false);
    remove.onclick = () => submit(true);
  } catch (e) { if (form.isConnected) toast(e.message); }
}

function setUnread(count) {
  const badge = $('#admin-unread');
  badge.textContent = count ? String(count) : '';
  badge.title = 'Непрочитанных сообщений: ' + count;
}

async function loadUnread() {
  const phone = account.phone;
  try {
    const {unread} = await api('/admin/unread');
    if (account?.is_admin && account.phone === phone && view !== 'admin') setUnread(unread);
  } catch (e) { console.warn(e.message); }
}

let inboxRequest = 0;
async function loadInbox() {
  const list = $('#threads');
  if (!list) return;
  const request = ++inboxRequest;
  try {
    const info = await api('/admin');
    if (!list.isConnected || request !== inboxRequest) return;
    setUnread(info.chats.reduce((sum, chat) => sum + Number(chat.unread), 0));
    const roles = $('#roles-list');
    roles.replaceChildren();
    for (const phone of info.admins) {
      const row = document.createElement('p');
      row.textContent = phone + ' ';
      if (!info.permanent_admins.includes(phone)) {
        const button = document.createElement('button');
        button.className = 'text-button';
        button.textContent = 'Снять права';
        button.onclick = () => changeRole(phone, 'DELETE');
        row.append(button);
      }
      roles.append(row);
    }
    list.replaceChildren();
    const unread = $('[data-inbox="unread"]').getAttribute('aria-pressed') === 'true';
    const chats = info.chats.filter(chat => (Number(chat.unread) > 0) === unread);
    if (!chats.length) list.textContent = unread ? 'Непрочитанных чатов нет.' : 'Прочитанных чатов нет.';
    for (const chat of chats) {
      const button = document.createElement('button');
      button.className = 'secondary';
      button.textContent = chat.phone;
      if (Number(chat.unread)) {
        button.textContent += ' · Непрочитанных: ' + chat.unread;
      }
      const date = document.createElement('time');
      date.dateTime = chat.latest_at;
      date.textContent = new Date(chat.latest_at).toLocaleString('ru-RU', {dateStyle:'short', timeStyle:'short'});
      button.append(date);
      button.onclick = () => showChat($('#admin-chat'), '/admin/chats/' + chat.uid, chat.phone);
      list.append(button);
    }
  } catch (e) {
    if (list.isConnected && request === inboxRequest) {
      list.textContent = e.message;
      $('#admin-chat').replaceChildren();
      $('#roles-list').replaceChildren();
    }
  }
}

function showChat(container, path, title) {
  container.innerHTML = `<article class="panel"><h2>${esc(title)}</h2>
    <div id="messages" aria-live="polite"></div><form id="chat-form">
    <label>Сообщение<textarea required maxlength="2000" rows="3"></textarea></label>
    <button class="primary">Отправить</button></form></article>`;
  const form = $('#chat-form');
  form.dataset.path = path;
  form.onsubmit = async e => {
    e.preventDefault();
    const button = form.querySelector('button');
    const field = form.querySelector('textarea');
    if (!field.value.trim()) return;
    button.disabled = true;
    try {
      await api(path, 'POST', {body: field.value.trim()});
      field.value = '';
      await loadMessages();
    } catch (err) { toast(err.message); }
    finally { button.disabled = false; }
  };
  loadMessages();
}

let chatRead = 0;
async function loadMessages() {
  const form = $('#chat-form');
  if (!form) return;
  const seq = ++chatRead;
  try {
    const rows = await api(form.dataset.path);
    if (!form.isConnected || seq !== chatRead) return;
    $('#messages').innerHTML = rows.map(row => `<p class="chat-message"><b>${row.staff ? 'Поддержка' : 'Пользователь'}</b>
      <small>${esc(new Date(row.sent).toLocaleString('ru-RU'))}</small><br>${esc(row.body)}</p>`).join('')
      || '<p>Здесь появится переписка с поддержкой.</p>';
    if (view === 'admin' && !document.hidden) {
      const latest = rows.filter(row => !row.staff).at(-1);
      if (latest && Number(form.dataset.lastRead || 0) < latest.id) {
        await api(form.dataset.path + '/read/' + latest.id, 'PUT');
        form.dataset.lastRead = latest.id;
        if (form.isConnected) await loadInbox();
      }
    }
  } catch (e) { if (form.isConnected) $('#messages').textContent = e.message; }
}

async function refreshAccess() {
  if ($('#app').hidden || $('#modal').open) return;
  try {
    const latest = await api('/me');
    const changed = latest.is_admin !== account.is_admin || latest.expires !== account.expires;
    account = latest;
    $('[data-view=admin]').hidden = !latest.is_admin;
    if (view === 'admin' && !latest.is_admin) { goToView('support'); return; }
    if (!['admin','support'].includes(view) && (changed || (cid && view !== 'stats'))) await refresh();
  } catch (e) { toast(e.message); }
}
