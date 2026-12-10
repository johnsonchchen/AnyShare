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

function noteJoinRequests(requests) {
  const fresh = [];
  for (const item of requests || []) {
    if (!item || seenRequests.has(item.id)) continue;
    seenRequests.add(item.id);
    fresh.push(item);
  }
  return fresh;
}

function renderJoinRequests(container, requests, onDecide) {
  if (!container) return;
  const pending = requests || [];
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
    allow.addEventListener("click", () => onDecide(item.id, true, allow, row));
    const deny = document.createElement("button");
    deny.type = "button";
    deny.className = "ghost";
    deny.textContent = "拒絕";
    deny.addEventListener("click", () => onDecide(item.id, false, deny, row));
    row.append(allow, deny);
    card.append(text, row);
    container.appendChild(card);
  }
}

async function decideJoin(id, allow, button) {
  if (button) button.disabled = true;
  await fetch("/api/admit", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, allow }),
  });
}
