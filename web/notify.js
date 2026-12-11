const announced = new Set();

function remotePeers(peers) {
  return (peers || []).filter((peer) => peer && peer.local === false);
}

function noteArrivals(peers, onArrive) {
  const remote = remotePeers(peers);
  const online = new Set(remote.map((peer) => peer.deviceId));
  for (const id of [...announced]) {
    if (!online.has(id)) announced.delete(id);
  }
  const fresh = remote.filter((peer) => !announced.has(peer.deviceId));
  for (const peer of fresh) announced.add(peer.deviceId);
  if (fresh.length && onArrive) onArrive(fresh);
  return fresh;
}

function desktopNotice(title, body, url) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  const notice = new Notification(title, { body });
  notice.onclick = () => {
    window.focus();
    if (url) location.href = url;
    notice.close();
  };
}

function syncNotifyButton(button) {
  if (!button) return;
  button.hidden = !("Notification" in window) || Notification.permission !== "default";
}

function enableNotifications(button) {
  if (!("Notification" in window)) return Promise.resolve("denied");
  return Notification.requestPermission().finally(() => syncNotifyButton(button));
}

const seenRequests = new Set();

function joinerKey(item) {
  return String((item && item.deviceName) || "裝置").trim().toLocaleLowerCase();
}

function sameJoiner(requests) {
  const grouped = [];
  const index = new Map();
  for (const item of requests || []) {
    if (!item) continue;
    const key = joinerKey(item);
    const found = index.get(key);
    if (found) {
      if (!found.ids.includes(item.id)) found.ids.push(item.id);
      continue;
    }
    const card = { ...item, ids: [item.id] };
    index.set(key, card);
    grouped.push(card);
  }
  return grouped;
}

function noteJoinRequests(requests) {
  const grouped = sameJoiner(requests);
  const current = new Set(grouped.map(joinerKey));
  for (const key of [...seenRequests]) {
    if (!current.has(key)) seenRequests.delete(key);
  }
  const fresh = [];
  for (const item of grouped) {
    const key = joinerKey(item);
    if (seenRequests.has(key)) continue;
    seenRequests.add(key);
    fresh.push(item);
  }
  return fresh;
}

function renderJoinRequests(container, requests, onDecide) {
  if (!container) return;
  const pending = sameJoiner(requests);
  container.hidden = pending.length === 0;
  container.replaceChildren();
  for (const item of pending) {
    const card = document.createElement("div");
    card.className = "join-request";
    const text = document.createElement("p");
    text.textContent = (item.deviceName || "裝置") + " 想加入對話";
    const row = document.createElement("div");
    const allow = document.createElement("button");
    allow.type = "button";
    allow.className = "primary";
    allow.textContent = "加入";
    allow.addEventListener("click", () => onDecide(item.ids, true, allow, row));
    const deny = document.createElement("button");
    deny.type = "button";
    deny.className = "ghost";
    deny.textContent = "拒絕";
    deny.addEventListener("click", () => onDecide(item.ids, false, deny, row));
    row.append(allow, deny);
    card.append(text, row);
    container.appendChild(card);
  }
}

async function decideJoin(id, allow, button) {
  if (button) button.disabled = true;
  const ids = Array.isArray(id) ? id : [id];
  await Promise.all(ids.filter(Boolean).map((one) => fetch("/api/admit", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: one, allow }),
  })));
}
