const codeEl = document.querySelector("#code");
const qrWrap = document.querySelector("#qr-wrap");
const qrImg = document.querySelector("#qr");
const qrTtl = document.querySelector("#qr-ttl");
const urlsEl = document.querySelector("#urls");
let shownToken = "";
const peersEl = document.querySelector("#peers");
const firewallEl = document.querySelector("#firewall");
const notice = document.querySelector("#notice");

function setNotice(text) {
  notice.textContent = text || "";
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    setNotice("已複製");
  } catch {
    setNotice(text);
  }
}

function renderUrls(info) {
  urlsEl.replaceChildren();
  const rows = [];
  if (info.primary) rows.push(["給手機的網址", info.primary]);
  for (const extra of info.others || []) rows.push(["其他網卡", extra]);
  if (!rows.length) {
    const p = document.createElement("p");
    p.className = "fine";
    p.textContent = "目前沒有區域網路位址。請先連上 Wi-Fi，或讓手機開熱點後再重新開啟程式。";
    urlsEl.appendChild(p);
    return;
  }
  for (const [label, url] of rows) {
    const row = document.createElement("div");
    row.className = "url";
    const text = document.createElement("div");
    const name = document.createElement("div");
    name.className = "fine";
    name.textContent = label;
    const value = document.createElement("div");
    value.textContent = url;
    text.append(name, value);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost";
    button.textContent = "複製";
    button.addEventListener("click", () => copyText(url));
    row.append(text, button);
    urlsEl.appendChild(row);
  }
}

function renderQr(info) {
  if (!info.qrUrl || !info.qrToken) {
    qrWrap.hidden = true;
    shownToken = "";
    return;
  }
  qrWrap.hidden = false;
  if (shownToken !== info.qrToken) {
    shownToken = info.qrToken;
    qrImg.src = `/api/qr.svg?v=${encodeURIComponent(info.qrToken)}`;
  }
  const sec = Math.max(0, Number(info.qrRemaining) || 0);
  const minutes = Math.floor(sec / 60);
  const seconds = String(sec % 60).padStart(2, "0");
  qrTtl.textContent = `QR code 和配對碼剩餘 ${minutes}:${seconds}，時間到會一起換成新的`;
}

function renderPeers(peers) {
  const remote = remotePeers(peers);
  if (!remote.length) {
    peersEl.textContent = "還沒有裝置進入對話。";
    return;
  }
  peersEl.textContent = "在線上：" + remote.map((peer) => peer.deviceName).join("、");
}

function renderArrivals(peers) {
  const remote = remotePeers(peers);
  const arrival = document.querySelector("#arrival");
  const arrivalText = document.querySelector("#arrival-text");
  if (!remote.length) {
    arrival.hidden = true;
  } else {
    arrival.hidden = false;
    arrivalText.textContent = remote.map((peer) => peer.deviceName).join("、") + " 已連上這台電腦";
  }
  noteArrivals(peers, (fresh) => {
    const names = fresh.map((peer) => peer.deviceName).join("、");
    desktopNotice(names + " 已連上", "點一下展開對話", "/");
  });
}

async function refresh() {
  const response = await fetch("/api/host-info");
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    codeEl.textContent = "------";
    setNotice(data.error || "連線資訊只顯示在這台電腦");
    return;
  }
  codeEl.textContent = data.code;
  renderQr(data);
  renderUrls(data);
  const pending = data.requests || [];
  renderJoinRequests(document.querySelector("#join-requests"), pending, decideJoin);
  const fresh = noteJoinRequests(pending);
  if (fresh.length) {
    desktopNotice(fresh.map((item) => item.deviceName).join("、") + " 想加入", "請在連線頁面按加入", "/host");
  }
  renderArrivals(data.peers || []);
  renderPeers(data.peers || []);
  firewallEl.textContent = data.firewall === "ok"
    ? ""
    : "若手機打不開網址，請允許這個程式通過私人網路的防火牆。";
}

document.querySelector("#copy-code").addEventListener("click", () => {
  const code = codeEl.textContent.trim();
  if (code && code !== "------") copyText(code);
});

document.querySelector("#rotate").addEventListener("click", async () => {
  if (!window.confirm("換一組配對碼後，手機要重新輸入。")) return;
  const response = await fetch("/api/rotate-code", { method: "POST" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    setNotice(data.error || "沒有換成新配對碼");
    return;
  }
  setNotice("已換成新配對碼");
  refresh();
});

const enableNotify = document.querySelector("#enable-notify");
enableNotify.addEventListener("click", () => enableNotifications(enableNotify));
syncNotifyButton(enableNotify);
refresh();
setInterval(refresh, 1000);
