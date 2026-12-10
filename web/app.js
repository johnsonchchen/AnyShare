const boot = document.querySelector("#boot");
const gate = document.querySelector("#gate");
const wait = document.querySelector("#wait");
const waitText = document.querySelector("#wait-text");
const chat = document.querySelector("#chat");
const pairForm = document.querySelector("#pair-form");
const codeInput = document.querySelector("#code");
const nameInput = document.querySelector("#name");
const gateError = document.querySelector("#gate-error");
const log = document.querySelector("#log");
const presence = document.querySelector("#presence");
const composer = document.querySelector("#composer");
const textInput = document.querySelector("#text");
const fileInput = document.querySelector("#file");
const chatError = document.querySelector("#chat-error");
const lightbox = document.querySelector("#lightbox");
const lightboxImg = document.querySelector("#lightbox-img");
const lightboxDownload = document.querySelector("#lightbox-download");
const pending = document.querySelector("#pending");
const pendingImg = document.querySelector("#pending-img");
const pendingNote = document.querySelector("#pending-note");
const lightboxStatus = document.querySelector("#lightbox-status");
let pendingFile = null;
let pendingUrl = "";

const seen = new Set();
let me = null;
let after = 0;
let polling = false;
let lastDay = "";

function deviceId() {
  let id = localStorage.getItem("lmse-device");
  if (!id) {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    id = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    localStorage.setItem("lmse-device", id);
  }
  return id;
}

function savedName(fallback) {
  return localStorage.getItem("lmse-name") || fallback;
}

function enteredName() {
  const name = nameInput.value.trim();
  if (!name) {
    gateError.textContent = "請先輸入你的名字";
    nameInput.focus();
    return "";
  }
  localStorage.setItem("lmse-name", name);
  return name;
}

function showGate() {
  polling = false;
  boot.hidden = true;
  wait.hidden = true;
  chat.hidden = true;
  gate.hidden = false;
  const fromQr = Boolean(joinTokenFromPath());
  nameInput.value = localStorage.getItem("lmse-name") || "";
  document.querySelector("#host-block").hidden = fromQr;
  document.querySelector("#qr-join").hidden = !fromQr;
  nameInput.focus();
}

function showWait(deviceName) {
  polling = false;
  boot.hidden = true;
  gate.hidden = true;
  chat.hidden = true;
  wait.hidden = false;
  waitText.textContent = "等待主機同意「" + (deviceName || "這台裝置") + "」加入…";
}

function showChat(session) {
  me = session;
  localStorage.setItem("lmse-name", session.deviceName);
  boot.hidden = true;
  gate.hidden = true;
  wait.hidden = true;
  chat.hidden = false;
  document.querySelector("#me-name").textContent = session.deviceName || "";
  document.querySelector("#host-panel").hidden = !session.host;
  document.querySelector("#claim-host").hidden = !!session.host;
  if (!polling) poll();
  heartbeat();
  watchJoinRequests();
}

async function waitForAdmit(requestId, deviceName) {
  showWait(deviceName);
  const started = Date.now();
  while (Date.now() - started < 130000) {
    const response = await fetch("/api/request?id=" + encodeURIComponent(requestId));
    const data = await readJson(response);
    if (response.ok && data.status === "accepted") {
      data.local = false;
      if (location.pathname.startsWith("/j/")) history.replaceState(null, "", "/");
      showChat(data);
      return;
    }
    if (response.ok && data.status === "pending") {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      continue;
    }
    showGate();
    gateError.textContent = data.error || "這台電腦沒有允許加入";
    return;
  }
  showGate();
  gateError.textContent = "這台電腦還沒有回應，請再試一次";
}

let watchingJoins = false;

let shownQr = "";
let hostCollapsed = false;
let hostFoldedOnce = false;

function setHostCollapsed(collapsed) {
  hostCollapsed = collapsed;
  const panel = document.querySelector("#host-panel");
  const toggle = document.querySelector("#host-toggle");
  panel.classList.toggle("collapsed", collapsed);
  toggle.hidden = false;
  toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
  toggle.textContent = collapsed ? "拉開" : "縮小";
}

function fillLink(id, title, value, detail) {
  const box = document.querySelector(id);
  box.replaceChildren();
  if (!value) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const heading = document.createElement("strong");
  heading.textContent = title;
  const address = document.createElement("span");
  address.textContent = value;
  const note = document.createElement("span");
  note.textContent = detail;
  box.append(heading, address, note);
}

function renderHostPanel(info) {
  const panel = document.querySelector("#host-panel");
  panel.hidden = false;
  const codeEl = document.querySelector("#pair-code");
  const qrWrap = document.querySelector("#qr-wrap");
  const qrImg = document.querySelector("#qr");
  const qrTtl = document.querySelector("#qr-ttl");
  codeEl.textContent = info.code || "------";
  const links = [info.primary, ...(info.others || [])].filter(Boolean);
  const internet = links.find((url) => url.startsWith("https://")) || "";
  const local = links.find((url) => url.startsWith("http://")) || "";
  let internetText = internet;
  if (!info.internetUp) internetText = "現在沒有外網，QR code 已改成內網位址。";
  else if (!internet && info.tunnelStatus === "starting") internetText = "外網網址準備中。稍候會自動換成 https QR code。";
  else if (!internet) internetText = "外網網址還沒建立。QR code 先用內網位址。";
  fillLink(
    "#link-internet",
    "外網",
    internetText,
    "筆電和手機都要能上網。手機可以走行動網路，或連另一個有外網的 Wi-Fi。沒有外網時不要用這個 https 網址。",
  );
  fillLink(
    "#link-local",
    "內網",
    local || "筆電連上同一個 Wi-Fi 或手機熱點後，這裡會出現 http 網址。",
    "沒有外網時用這個。手機熱點或同一個 Wi-Fi，打開這個 http 網址。",
  );
  document.querySelector("#firewall").textContent = info.firewall === "ok"
    ? ""
    : "若熱點或區網打不開網址，請允許這個程式通過私人網路和公用網路的防火牆。";
  if (!info.qrUrl || !info.qrToken) {
    qrWrap.hidden = true;
    shownQr = "";
  } else {
    qrWrap.hidden = false;
    const qrKey = `${info.qrToken}|${info.qrUrl || ""}`;
    if (shownQr !== qrKey) {
      shownQr = qrKey;
      qrImg.src = `/api/qr.svg?v=${encodeURIComponent(qrKey)}`;
    }
    const sec = Math.max(0, Number(info.qrRemaining) || 0);
    const minutes = Math.floor(sec / 60);
    const seconds = String(sec % 60).padStart(2, "0");
    const internetQr = (info.qrUrl || "").startsWith("https://");
    document.querySelector("#qr-target").textContent = info.qrUrl || "";
    document.querySelector("#qr-kind").textContent = internetQr
      ? "這張 QR code 裡是下面這個 https 網址。瀏覽器上方的 10. 開頭是這台電腦自己的頁面，不是給手機掃的。"
      : "這張 QR code 裡是下面這個內網網址。只有跟這台電腦在同一個 Wi-Fi 或熱點才掃。";
    document.querySelector("#link-local").hidden = internetQr;
    qrTtl.textContent = `剩餘 ${minutes}:${seconds}`;
  }
  const others = (info.peers || []).filter((peer) => !me || peer.deviceId !== me.deviceId);
  if (others.length && !hostFoldedOnce) {
    hostFoldedOnce = true;
    setHostCollapsed(true);
  }
}

function watchJoinRequests() {
  if (watchingJoins || !me || !me.host) return;
  watchingJoins = true;
  const box = document.querySelector("#join-requests");
  const loop = async () => {
    while (me && me.host && chat.hidden === false) {
      try {
        const response = await fetch("/api/host-info");
        if (response.status === 403) {
          me.host = false;
          document.querySelector("#host-panel").hidden = true;
          document.querySelector("#claim-host").hidden = false;
          break;
        }
        if (response.ok) {
          const data = await response.json();
          renderHostPanel(data);
          const pending = data.requests || [];
          renderJoinRequests(box, pending, decideJoin);
          const fresh = noteJoinRequests(pending);
          if (fresh.length) {
            desktopNotice(fresh.map((item) => item.deviceName).join("、") + " 想加入", "請在主機畫面上按加入");
          }
        }
      } catch {
        /* the poll loop reports a dropped connection */
      }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    watchingJoins = false;
  };
  loop();
}

async function readJson(response) {
  return response.json().catch(() => ({}));
}

function joinTokenFromPath() {
  const match = location.pathname.match(/^\/j\/([A-Za-z0-9_-]+)$/);
  return match ? match[1] : "";
}

async function bootSession() {
  try {
    const existing = await fetch("/api/session");
    if (existing.ok) {
      showChat(await existing.json());
      return;
    }
    showGate();
  } catch {
    showGate();
    gateError.textContent = "沒有連上，請確認這個網址還開著";
  }
}

async function startHost() {
  gateError.textContent = "";
  const name = enteredName();
  if (!name) return;
  const response = await fetch("/api/become-host", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ deviceId: deviceId(), deviceName: name }),
  });
  const data = await readJson(response);
  if (!response.ok) {
    gateError.textContent = data.error || "現在不能當主機";
    return;
  }
  data.host = true;
  showChat(data);
}

async function joinWithToken(token, name) {
  const response = await fetch("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, deviceId: deviceId(), deviceName: name }),
  });
  const data = await readJson(response);
  if (response.ok && data.status === "pending") {
    await waitForAdmit(data.requestId, data.deviceName || name);
    return;
  }
  if (!response.ok) {
    showGate();
    gateError.textContent = data.error || "這個 QR code 已失效，請掃描新的";
    return;
  }
  data.local = false;
  showChat(data);
}

document.querySelector("#become-host").addEventListener("click", startHost);
document.querySelector("#qr-join-button").addEventListener("click", async () => {
  const name = enteredName();
  if (!name) return;
  await joinWithToken(joinTokenFromPath(), name);
});
document.querySelector("#claim-host").addEventListener("click", async () => {
  const response = await fetch("/api/become-host", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await readJson(response);
  if (!response.ok) {
    chatError.textContent = data.error || "現在不能當主機";
    return;
  }
  me.host = true;
  me.deviceName = data.deviceName || me.deviceName;
  document.querySelector("#claim-host").hidden = true;
  watchJoinRequests();
});
document.querySelector("#host-toggle").addEventListener("click", () => {
  hostFoldedOnce = true;
  setHostCollapsed(!hostCollapsed);
});
document.querySelector("#copy-code").addEventListener("click", async () => {
  const code = document.querySelector("#pair-code").textContent.trim();
  const notice = document.querySelector("#host-notice");
  if (!code || code === "------") return;
  try {
    await navigator.clipboard.writeText(code);
    notice.textContent = "已複製";
  } catch {
    notice.textContent = code;
  }
});
document.querySelector("#rotate").addEventListener("click", async () => {
  if (!window.confirm("換成新的 QR code 和配對碼。已經在對話裡的裝置不用重進。")) return;
  const response = await fetch("/api/rotate-code", { method: "POST" });
  const data = await readJson(response);
  const notice = document.querySelector("#host-notice");
  if (!response.ok) {
    notice.textContent = data.error || "沒有換成新配對碼";
    return;
  }
  notice.textContent = "已換成新的";
});

pairForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  gateError.textContent = "";
  const name = enteredName();
  if (!name) return;
  const code = codeInput.value.replace(/\D/g, "");
  const response = await fetch("/api/pair", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, deviceId: deviceId(), deviceName: name }),
  });
  const data = await readJson(response);
  if (response.ok && data.status === "pending") {
    await waitForAdmit(data.requestId, data.deviceName || nameInput.value);
    return;
  }
  if (!response.ok) {
    gateError.textContent = data.error || "沒有連上";
    return;
  }
  data.local = false;
  showChat(data);
});

function dayKey(at) {
  const date = new Date(at);
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function dayLabel(at) {
  return new Intl.DateTimeFormat("zh-Hant", { month: "numeric", day: "numeric", weekday: "short" }).format(new Date(at));
}

function timeLabel(at) {
  return new Intl.DateTimeFormat("zh-Hant", { hour: "2-digit", minute: "2-digit" }).format(new Date(at));
}

function nearBottom() {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 90;
}

function appendMessage(message, force) {
  if (!message || seen.has(message.id)) return;
  if (message.kind === "notice" && me && message.deviceId === me.deviceId) {
    seen.add(message.id);
    return;
  }
  const follow = force || nearBottom() || seen.size === 0;
  seen.add(message.id);
  const empty = log.querySelector(".empty");
  if (empty) empty.remove();
  const day = dayKey(message.at);
  if (day !== lastDay) {
    lastDay = day;
    const marker = document.createElement("li");
    marker.className = "day";
    marker.textContent = dayLabel(message.at);
    log.appendChild(marker);
  }
  if (message.kind === "notice") {
    const item = document.createElement("li");
    item.className = "notice";
    item.textContent = message.text || (message.deviceName || "裝置") + " 已離開";
    log.appendChild(item);
    if (follow) log.scrollTop = log.scrollHeight;
    return;
  }
  const mine = me && message.deviceId === me.deviceId;
  const item = document.createElement("li");
  item.className = mine ? "mine" : "theirs";
  if (!mine) {
    const who = document.createElement("span");
    who.className = "who";
    who.textContent = message.deviceName || "裝置";
    item.appendChild(who);
  }
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if ((message.kind === "image" || message.kind === "file") && message.mediaId) {
    if (message.kind === "image") {
      const image = document.createElement("img");
      image.alt = message.fileName || "照片";
      image.src = `/api/media/${message.mediaId}`;
      image.addEventListener("click", () => openPhoto(message, image.src));
      image.addEventListener("error", () => {
        image.replaceWith(Object.assign(document.createElement("p"), { textContent: "照片讀取失敗" }));
      });
      bubble.appendChild(image);
    } else {
      const card = document.createElement("p");
      card.className = "file-card";
      card.textContent = message.fileName || "檔案";
      const size = document.createElement("span");
      size.className = "file-size";
      size.textContent = formatSize(message.bytes || 0);
      card.appendChild(size);
      bubble.appendChild(card);
    }
    bubble.appendChild(saveControls(message));
  }
  if (message.text) {
    const paragraph = document.createElement("p");
    paragraph.textContent = message.text;
    bubble.appendChild(paragraph);
  }
  const time = document.createElement("time");
  time.dateTime = new Date(message.at).toISOString();
  time.textContent = timeLabel(message.at);
  bubble.appendChild(time);
  item.appendChild(bubble);
  log.appendChild(item);
  if (follow) log.scrollTop = log.scrollHeight;
}

function showEmpty() {
  if (seen.size || log.querySelector(".empty")) return;
  const item = document.createElement("li");
  item.className = "empty";
  item.textContent = "從這台電腦或手機送出第一則文字或照片。";
  log.appendChild(item);
}

let titleTimer = 0;

function renderPeers(peers) {
  const others = (peers || []).filter((peer) => !me || peer.deviceId !== me.deviceId);
  if (!others.length) {
    presence.textContent = "目前只有這台裝置在線上";
  } else {
    presence.textContent = others.map((peer) => peer.deviceName).join("、") + " 在線上";
  }
  if (!me || !me.host) return;
  noteArrivals(peers, (fresh) => {
    const names = fresh.map((peer) => peer.deviceName).join("、");
    presence.textContent = names + " 已連上，可以直接傳訊";
    document.title = names + " 已連上";
    clearTimeout(titleTimer);
    titleTimer = setTimeout(() => {
      document.title = "本機訊息";
    }, 8000);
    desktopNotice(names + " 已連上", "可以直接開始對話");
  });
}

async function poll() {
  polling = true;
  const first = await fetch(`/api/messages?after=0&wait=0`);
  if (first.status === 401) {
    showGate();
    return;
  }
  if (!first.ok) {
    presence.textContent = "連線中斷，正在重試";
    setTimeout(poll, 1500);
    return;
  }
  const opened = await first.json();
  after = opened.next || 0;
  for (const message of opened.messages || []) appendMessage(message, true);
  showEmpty();
  renderPeers(opened.peers);
  log.scrollTop = log.scrollHeight;
  while (polling) {
    try {
      const response = await fetch(`/api/messages?after=${after}&wait=1`);
      if (response.status === 401) {
        showGate();
        return;
      }
      if (!response.ok) throw new Error("poll");
      const data = await response.json();
      after = Math.max(after, data.next || 0);
      for (const message of data.messages || []) appendMessage(message, false);
      renderPeers(data.peers);
    } catch {
      if (!polling) return;
      presence.textContent = "連線中斷，正在重試";
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
  }
}

async function heartbeat() {
  while (chat.hidden === false) {
    try {
      const response = await fetch("/api/heartbeat", { method: "POST" });
      if (response.ok) {
        const data = await response.json();
        renderPeers(data.peers);
      }
    } catch {
      /* the poll loop reports the outage */
    }
    await new Promise((resolve) => setTimeout(resolve, 8000));
  }
}

function formatSize(bytes) {
  const size = Number(bytes) || 0;
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
  return (size / 1024 / 1024).toFixed(1) + " MB";
}

function attachmentName(message) {
  if (message.fileName) return message.fileName;
  if (message.mime === "image/png") return "photo.png";
  if (message.mime === "image/webp") return "photo.webp";
  if (message.mime === "image/gif") return "photo.gif";
  return message.kind === "file" ? "file" : "photo.jpg";
}

function stageFile(file) {
  if (!file) return;
  clearPending();
  pendingFile = file;
  const image = file.type.startsWith("image/");
  pendingImg.hidden = !image;
  if (image) {
    pendingUrl = URL.createObjectURL(file);
    pendingImg.src = pendingUrl;
    pendingNote.textContent = "按送出才會傳出";
  } else {
    pendingNote.textContent = file.name + " · " + formatSize(file.size) + "，按送出才會傳出";
  }
  pending.hidden = false;
  chatError.textContent = "";
}

function clearPending() {
  if (pendingUrl) URL.revokeObjectURL(pendingUrl);
  pendingUrl = "";
  pendingFile = null;
  pendingImg.removeAttribute("src");
  pending.hidden = true;
}

async function sendComposer(event) {
  event.preventDefault();
  const text = textInput.value.trim();
  const file = pendingFile;
  if (!text && !file) return;
  chatError.textContent = "";
  const button = composer.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    if (file) {
      chatError.textContent = "傳送中 0%";
      await sendFile(file, (pct) => {
        chatError.textContent = `傳送中 ${pct}%`;
      });
      clearPending();
      chatError.textContent = "";
    }
    if (text) {
      const response = await fetch("/api/messages", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      const data = await readJson(response);
      if (!response.ok) throw new Error(data.error || "沒有送出");
      appendMessage(data.message, true);
      after = Math.max(after, data.next || 0);
      textInput.value = "";
      textInput.style.height = "auto";
    }
  } catch (error) {
    chatError.textContent = error.message;
  } finally {
    button.disabled = false;
    textInput.focus();
  }
}

async function fileToPayload(file) {
  try {
    const bitmap = await createImageBitmap(file);
    const limit = 1600;
    const scale = Math.min(1, limit / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.82));
    if (!blob) throw new Error("empty");
    return blob;
  } catch {
    if (/^image\/(jpeg|png|webp|gif)$/.test(file.type) && file.size <= 8 * 1024 * 1024) return file;
    throw new Error("這張照片格式讀不到，請改傳 JPG 或 PNG");
  }
}

function openPhoto(message, src) {
  lightboxImg.src = src;
  lightboxDownload.dataset.mediaId = message.mediaId;
  lightboxDownload.dataset.fileName = attachmentName(message);
  lightboxDownload.dataset.kind = message.kind || "image";
  lightboxStatus.textContent = "";
  lightbox.showModal();
}

function saveControls(message) {
  const row = document.createElement("div");
  row.className = "save-row";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "download";
  button.textContent = "下載";
  const label = document.createElement("span");
  label.className = "save-label";
  const track = document.createElement("span");
  track.className = "save-track";
  const bar = document.createElement("span");
  bar.className = "save-bar";
  track.appendChild(bar);
  button.addEventListener("click", () => saveAttachment(message, { button, label, bar }));
  row.append(button, label, track);
  return row;
}

function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function saveAttachment(message, ui) {
  const button = ui.button;
  const label = ui.label;
  const bar = ui.bar;
  const name = attachmentName(message);
  button.disabled = true;
  if (label) label.textContent = "下載中 0%";
  if (bar) bar.style.width = "0%";
  const xhr = new XMLHttpRequest();
  xhr.open("GET", `/api/media/${message.mediaId}`);
  xhr.responseType = "blob";
  xhr.onprogress = (event) => {
    if (event.lengthComputable && event.total > 0) {
      const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
      if (label) label.textContent = `下載中 ${pct}%`;
      if (bar) bar.style.width = pct + "%";
    } else if (label) {
      label.textContent = "下載中 " + formatSize(event.loaded);
    }
  };
  xhr.onload = () => {
    button.disabled = false;
    if (xhr.status < 200 || xhr.status >= 300) {
      if (label) label.textContent = "下載沒有完成";
      return;
    }
    if (bar) bar.style.width = "100%";
    if (label) label.textContent = "下載完成";
    saveBlob(xhr.response, name);
  };
  xhr.onerror = () => {
    button.disabled = false;
    if (label) label.textContent = "下載中斷";
  };
  xhr.send();
}

function uploadBlob(url, blob, headers, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    Object.entries(headers).forEach(([key, value]) => xhr.setRequestHeader(key, value));
    xhr.upload.onprogress = (event) => {
      if (!onProgress || !event.lengthComputable || event.total <= 0) return;
      onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || "{}"); } catch { data = {}; }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(data.error || "沒有送出"));
    };
    xhr.onerror = () => reject(new Error("傳送中斷"));
    xhr.send(blob);
  });
}

async function sendFile(file, onProgress) {
  let blob = file;
  let name = file.name || "file";
  if (file.type.startsWith("image/")) {
    blob = await fileToPayload(file);
    if (blob.type === "image/jpeg" && !/\.jpe?g$/i.test(name)) {
      name = name.replace(/\.[^.]+$/, "") + ".jpg";
    }
  }
  const data = await uploadBlob("/api/files", blob, {
    "Content-Type": blob.type || file.type || "application/octet-stream",
    "X-File-Name": encodeURIComponent(name),
  }, onProgress);
  appendMessage(data.message, true);
  after = Math.max(after, data.next || 0);
}

composer.addEventListener("submit", sendComposer);
document.querySelector("#pending-clear").addEventListener("click", clearPending);
textInput.addEventListener("keydown", (event) => {
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  if (event.key === "Enter" && !event.shiftKey && !coarse && !event.isComposing) {
    event.preventDefault();
    composer.requestSubmit();
  }
});
textInput.addEventListener("input", () => {
  textInput.style.height = "auto";
  textInput.style.height = Math.min(textInput.scrollHeight, 120) + "px";
});
document.querySelector("#pick").addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  const file = fileInput.files && fileInput.files[0];
  fileInput.value = "";
  stageFile(file);
});
document.addEventListener("paste", (event) => {
  if (chat.hidden) return;
  const items = event.clipboardData && event.clipboardData.items;
  if (!items) return;
  for (const item of items) {
    if (item.type.startsWith("image/")) {
      event.preventDefault();
      stageFile(item.getAsFile());
      return;
    }
  }
});
chat.addEventListener("dragover", (event) => {
  event.preventDefault();
  chat.classList.add("drop");
});
chat.addEventListener("dragleave", () => chat.classList.remove("drop"));
chat.addEventListener("drop", (event) => {
  event.preventDefault();
  chat.classList.remove("drop");
  const file = event.dataTransfer.files && event.dataTransfer.files[0];
  if (file) stageFile(file);
});
document.querySelector("#rename").addEventListener("click", async () => {
  const next = window.prompt("這台裝置的名稱", me ? me.deviceName : "");
  if (!next) return;
  const response = await fetch("/api/profile", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ deviceName: next }),
  });
  const data = await readJson(response);
  if (!response.ok) {
    chatError.textContent = data.error || "名稱沒有改成";
    return;
  }
  me.deviceName = data.deviceName;
  localStorage.setItem("lmse-name", data.deviceName);
});
document.querySelector("#logout").addEventListener("click", async () => {
  await fetch("/api/logout", { method: "POST" });
  me = null;
  location.reload();
});
window.addEventListener("pagehide", () => {
  if (!me) return;
  navigator.sendBeacon("/api/goodbye");
});
lightboxDownload.addEventListener("click", (event) => {
  event.stopPropagation();
  const mediaId = lightboxDownload.dataset.mediaId;
  if (!mediaId) return;
  saveAttachment(
    { mediaId, fileName: lightboxDownload.dataset.fileName, kind: lightboxDownload.dataset.kind },
    { button: lightboxDownload, label: lightboxStatus, bar: null },
  );
});
lightbox.addEventListener("click", (event) => {
  if (event.target.closest("button")) return;
  lightbox.close();
});

bootSession();
