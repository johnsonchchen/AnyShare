package com.localmessage.senteasily

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

object HostRuntime {
    const val PORT = 8765
    private val started = AtomicBoolean(false)
    lateinit var hub: Hub

    fun ensure(context: Context) {
        if (!started.compareAndSet(false, true)) return
        val app = context.applicationContext
        hub = Hub(File(app.filesDir, "host-data"))
        thread(name = "lmse-sweep", isDaemon = true) { hub.sweep() }
        thread(name = "lmse-internet", isDaemon = true) { watchInternet(app) }
        thread(name = "lmse-tunnel", isDaemon = true) { watchTunnel(app) }
        val server = ServerSocket()
        server.reuseAddress = true
        server.bind(InetSocketAddress("0.0.0.0", PORT))
        thread(name = "lmse-http", isDaemon = true) { serve(app, server) }
        thread(name = "lmse-discover", isDaemon = true) { listenDiscovery(app) }
        thread(name = "lmse-pairdir", isDaemon = true) {
            PairDirectory.publishLoop { hub.code() to hub.publicUrl }
        }
    }

    private fun listenDiscovery(context: Context) {
        try {
            val wifi = context.getSystemService(Context.WIFI_SERVICE) as WifiManager
            val multicast = wifi.createMulticastLock("lmse-discover")
            multicast.setReferenceCounted(false)
            multicast.acquire()
        } catch (_: Exception) {
        }
        val socket = try {
            DatagramSocket(null).also {
                it.reuseAddress = true
                it.broadcast = true
                it.bind(InetSocketAddress(8766))
            }
        } catch (_: Exception) {
            return
        }
        val buffer = ByteArray(256)
        while (true) {
            try {
                val packet = DatagramPacket(buffer, buffer.size)
                socket.receive(packet)
                val text = String(packet.data, packet.offset, packet.length, Charsets.UTF_8).trim()
                val given = text.removePrefix("LMSE1").trim()
                if (!text.startsWith("LMSE1") || !hub.matchesCode(given)) continue
                val reply = "LMSE1\n".toByteArray()
                socket.send(DatagramPacket(reply, reply.size, packet.address, packet.port))
            } catch (_: Exception) {
            }
        }
    }

    private fun serve(context: Context, server: ServerSocket) {
        val pool = Executors.newCachedThreadPool()
        while (true) {
            val socket = server.accept()
            pool.execute {
                try {
                    socket.soTimeout = 60000
                    PhoneServer(context).handle(socket)
                } catch (_: Exception) {
                } finally {
                    try {
                        socket.close()
                    } catch (_: Exception) {
                    }
                }
            }
        }
    }

    private fun watchInternet(context: Context) {
        var offlineSince = 0L
        while (true) {
            val online = reachable("1.1.1.1") || reachable("8.8.8.8")
            val now = System.currentTimeMillis()
            if (online) {
                offlineSince = 0L
                hub.holdExternal = false
                if (!hub.internetUp) hub.internetUp = true
            } else if (hub.internetUp) {
                if (offlineSince == 0L) {
                    offlineSince = now
                    if (hub.publicUrl.isNotEmpty()) hub.heldUrl = hub.publicUrl
                    hub.holdExternal = hub.heldUrl.isNotEmpty()
                } else if (now - offlineSince >= 30_000L) {
                    hub.internetUp = false
                    hub.holdExternal = false
                    hub.heldUrl = ""
                    hub.rotate()
                    offlineSince = 0L
                }
            }
            Thread.sleep(5000)
        }
    }

    private fun reachable(host: String): Boolean {
        return try {
            Socket().use { socket ->
                socket.connect(InetSocketAddress(host, 443), 2000)
                true
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun watchTunnel(context: Context) {
        val binary = File(context.applicationInfo.nativeLibraryDir, "libcloudflared.so")
        if (!binary.exists()) {
            hub.tunnelStatus = "failed"
            hub.tunnelDetail = "找不到外網程式"
            return
        }
        var delay = 3000L
        while (true) {
            hub.tunnelStatus = "starting"
            writeResolv(context)
            val process = try {
                ProcessBuilder(
                    binary.absolutePath,
                    "tunnel",
                    "--protocol",
                    "http2",
                    "--edge-ip-version",
                    "4",
                    "--url",
                    "http://127.0.0.1:$PORT",
                    "--no-autoupdate",
                ).directory(context.dataDir).redirectErrorStream(true).apply {
                    environment()["HOME"] = context.filesDir.absolutePath
                    environment()["TMPDIR"] = context.cacheDir.absolutePath
                    environment()["SSL_CERT_DIR"] = "/system/etc/security/cacerts"
                }.start()
            } catch (error: Exception) {
                hub.publicUrl = ""
                hub.tunnelStatus = "failed"
                hub.tunnelDetail = error.message ?: "外網程式沒有啟動"
                return
            }
            process.inputStream.bufferedReader().useLines { lines ->
                val pattern = Regex("https://[a-z0-9]+(?:-[a-z0-9]+)+\\.trycloudflare\\.com")
                for (line in lines) {
                    val match = pattern.find(line)
                    if (match != null) {
                        hub.publicUrl = match.value
                        hub.heldUrl = match.value
                        hub.tunnelStatus = "ready"
                        hub.tunnelDetail = ""
                        delay = 3000L
                    } else if (line.contains("429")) {
                        hub.tunnelDetail = line.trim().take(160)
                        delay = 90000L
                    } else if (line.contains("ERR") || line.contains("error", ignoreCase = true) || line.contains("fail", ignoreCase = true)) {
                        hub.tunnelDetail = line.trim().take(160)
                    }
                    if (line.contains("Tunnel not found")) {
                        hub.publicUrl = ""
                        if (!hub.holdExternal) hub.heldUrl = ""
                        hub.tunnelStatus = "starting"
                        process.destroy()
                        break
                    }
                }
            }
            process.waitFor()
            hub.publicUrl = ""
            hub.tunnelStatus = "starting"
            Thread.sleep(delay)
        }
    }

    private fun writeResolv(context: Context) {
        val servers = linkedSetOf<String>()
        try {
            val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            val link: LinkProperties? = manager.getLinkProperties(manager.activeNetwork)
            link?.dnsServers?.forEach { address ->
                if (address is Inet4Address && !address.isLoopbackAddress) {
                    address.hostAddress?.let { servers.add(it) }
                }
            }
        } catch (_: Exception) {
        }
        servers.add("1.1.1.1")
        servers.add("8.8.8.8")
        val body = servers.joinToString("\n") { "nameserver $it" } + "\noptions timeout:2 attempts:1\n"
        val dir = File(context.dataDir, "dns1")
        dir.mkdirs()
        File(dir, "resolv.conf").writeText(body)
    }

    fun lanUrls(context: Context): List<String> {
        val preferred = linkedSetOf<String>()
        val other = linkedSetOf<String>()
        fun keep(ip: String?, fromWifi: Boolean) {
            val host = ip?.substringBefore('%')?.trim().orEmpty()
            if (!usableHost(host)) return
            if (isPrivateLan(host)) preferred.add(host) else if (fromWifi) other.add(host)
        }
        wifiAddresses(context).forEach { keep(it, true) }
        if (wifiIsDefault(context)) keep(routeIpv4(), true)
        try {
            val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            for (network in manager.allNetworks) {
                val caps = manager.getNetworkCapabilities(network) ?: continue
                if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue
                val lan = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                    caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
                if (!lan) continue
                manager.getLinkProperties(network)?.linkAddresses?.forEach { link ->
                    keep(usableIpv4(link.address), true)
                }
            }
        } catch (_: Exception) {
        }
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces != null && interfaces.hasMoreElements()) {
                val nic = interfaces.nextElement()
                if (!nic.isUp || nic.isLoopback) continue
                val name = nic.name.lowercase(Locale.US)
                if (name.startsWith("tun") || name.startsWith("ppp") || name.startsWith("rmnet") ||
                    name.contains("ipsec") || name.contains("vpn") || name.contains("hamachi")
                ) {
                    continue
                }
                val fromWifi = name.startsWith("wlan") || name.startsWith("eth") ||
                    name.contains("wifi") || name.startsWith("ap")
                val addresses = nic.inetAddresses
                while (addresses.hasMoreElements()) keep(usableIpv4(addresses.nextElement()), fromWifi)
            }
        } catch (_: Exception) {
        }
        return (preferred + other).map { "http://$it:$PORT/" }
    }

    @Suppress("DEPRECATION")
    private fun wifiAddresses(context: Context): List<String> {
        return try {
            val wifi = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            listOfNotNull(formatIpv4(wifi.connectionInfo?.ipAddress ?: 0), formatIpv4(wifi.dhcpInfo?.ipAddress ?: 0))
        } catch (_: Exception) {
            emptyList()
        }
    }

    private fun wifiIsDefault(context: Context): Boolean {
        return try {
            val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            val caps = manager.getNetworkCapabilities(manager.activeNetwork) ?: return false
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) &&
                !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
        } catch (_: Exception) {
            false
        }
    }

    private fun routeIpv4(): String? {
        return try {
            DatagramSocket().use { socket ->
                socket.connect(InetAddress.getByName("8.8.8.8"), 53)
                usableIpv4(socket.localAddress)
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun formatIpv4(raw: Int): String? {
        if (raw == 0) return null
        return String.format(
            Locale.US,
            "%d.%d.%d.%d",
            raw and 0xff,
            raw shr 8 and 0xff,
            raw shr 16 and 0xff,
            raw shr 24 and 0xff,
        )
    }

    private fun usableHost(host: String): Boolean {
        val first = host.substringBefore('.').toIntOrNull() ?: return false
        if (first == 0 || first == 25 || first >= 224) return false
        return host.split('.').size == 4
    }

    private fun usableIpv4(address: java.net.InetAddress): String? {
        if (address !is Inet4Address || address.isLoopbackAddress || address.isLinkLocalAddress) return null
        val host = address.hostAddress ?: return null
        val first = host.substringBefore('.').toIntOrNull() ?: return null
        if (first == 25 || first >= 224) return null
        return host
    }

    private fun isPrivateLan(ip: String): Boolean {
        val parts = ip.split('.').mapNotNull { it.toIntOrNull() }
        if (parts.size != 4) return false
        val a = parts[0]
        val b = parts[1]
        return a == 10 || (a == 192 && b == 168) || (a == 172 && b in 16..31)
    }
}

class Hub(private val root: File) {
    private val lock = Any()
    private val media = File(root, "media")
    private val messagesFile = File(root, "messages.jsonl")
    private val hostFile = File(root, "host.json")
    private val messages = mutableListOf<JSONObject>()
    private val tokens = linkedMapOf<String, JSONObject>()
    private val requests = linkedMapOf<String, JSONObject>()
    private val peers = linkedMapOf<String, JSONObject>()
    private val fails = linkedMapOf<String, Pair<Int, Long>>()
    private var code = ""
    private var hostId = ""
    private var joinToken = ""
    private var joinExpires = 0L

    @Volatile var publicUrl = ""
    @Volatile var heldUrl = ""
    @Volatile var holdExternal = false
    @Volatile var tunnelStatus = "starting"
    @Volatile var tunnelDetail = ""
    @Volatile var internetUp = false

    init {
        root.mkdirs()
        media.mkdirs()
        loadHost()
        if (messagesFile.exists()) {
            messagesFile.readLines().forEach { line ->
                if (line.isBlank()) return@forEach
                try {
                    messages.add(JSONObject(line))
                } catch (_: Exception) {
                }
            }
        }
    }

    fun hostInfo(context: Context): JSONObject {
        val (token, remaining) = currentJoin()
        val urls = shareUrls(context)
        val primary = urls.firstOrNull().orEmpty()
        val others = JSONArray()
        urls.drop(1).forEach { others.put(it) }
        val pending = JSONArray()
        pendingRequests().forEach { item ->
            pending.put(JSONObject().put("id", item.getString("id")).put("deviceId", item.getString("deviceId")).put("deviceName", item.getString("deviceName")))
        }
        return JSONObject()
            .put("code", code())
            .put("port", HostRuntime.PORT)
            .put("primary", primary)
            .put("others", others)
            .put("qrUrl", if (primary.isEmpty()) "" else primary + "j/" + token)
            .put("qrToken", if (primary.isEmpty()) "" else token)
            .put("qrRemaining", if (primary.isEmpty()) 0 else remaining)
            .put("firewall", "ok")
            .put("tunnelStatus", tunnelStatus)
            .put("tunnelDetail", tunnelDetail)
            .put("internetUp", internetUp)
            .put("peers", peerArray())
            .put("requests", pending)
    }

    fun qrSvg(context: Context): String? {
        val urls = shareUrls(context)
        if (urls.isEmpty()) return null
        val (token, _) = currentJoin()
        return qrSvg(urls[0] + "j/" + token)
    }

    private fun shareUrls(context: Context): List<String> {
        if (!internetUp) return HostRuntime.lanUrls(context)
        val urls = mutableListOf<String>()
        val public = publicUrl.trimEnd('/')
        val held = heldUrl.trimEnd('/')
        if (public.isNotEmpty() && tunnelStatus == "ready") urls.add("$public/")
        else if (holdExternal && held.isNotEmpty()) urls.add("$held/")
        if (urls.isEmpty()) return urls
        HostRuntime.lanUrls(context).forEach { if (it !in urls) urls.add(it) }
        return urls
    }

    fun session(token: String): JSONObject? = synchronized(lock) {
        tokens[token]?.let { JSONObject(it.toString()) }
    }

    fun isHost(session: JSONObject?): Boolean = synchronized(lock) {
        session != null && hostId.isNotEmpty() && session.optString("deviceId") == hostId
    }

    fun issue(deviceId: String, deviceName: String): String = synchronized(lock) { issueLocked(deviceId, deviceName) }

    fun claimHost(deviceId: String): String = synchronized(lock) {
        if (hostId.isNotEmpty() && hostId != deviceId) return hostNameLocked().ifBlank { "另一台裝置" }
        hostId = deviceId
        saveHost()
        ""
    }

    fun releaseHost(deviceId: String) = synchronized(lock) {
        if (hostId == deviceId) {
            hostId = ""
            saveHost()
        }
    }

    fun rename(token: String, deviceName: String): JSONObject? = synchronized(lock) {
        val item = tokens[token] ?: return null
        item.put("deviceName", cleanName(deviceName))
        saveHost()
        JSONObject(item.toString())
    }

    fun revoke(token: String) = synchronized(lock) {
        if (tokens.remove(token) != null) saveHost()
    }

    fun rotate(): String = synchronized(lock) {
        fails.clear()
        rollJoin(System.currentTimeMillis())
        code
    }

    fun code(): String = synchronized(lock) { code }

    fun matchesCode(given: String): Boolean = synchronized(lock) {
        val digits = given.trim()
        digits.length == code.length && code.isNotEmpty() && MessageDigest.isEqual(digits.toByteArray(), code.toByteArray())
    }

    fun currentJoin(): Pair<String, Int> = synchronized(lock) {
        val now = System.currentTimeMillis()
        if (joinToken.isEmpty() || now >= joinExpires) rollJoin(now)
        joinToken to maxOf(0, ((joinExpires - now) / 1000).toInt())
    }

    fun acceptJoin(token: String): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        if (joinToken.isEmpty() || now >= joinExpires || token.length != joinToken.length) return false
        MessageDigest.isEqual(token.toByteArray(), joinToken.toByteArray())
    }

    fun assessCode(ip: String, given: String): String = synchronized(lock) {
        val now = System.currentTimeMillis()
        val previous = fails[ip]
        var count = previous?.first ?: 0
        val until = previous?.second ?: 0L
        if (count >= 5 && now < until) return "locked"
        if (now >= until) count = 0
        val matched = given.length == code.length && MessageDigest.isEqual(given.toByteArray(), code.toByteArray())
        if (matched) {
            fails.remove(ip)
            return "ok"
        }
        count += 1
        fails[ip] = count to now + (if (count >= 5) 60_000 else 300_000)
        if (count >= 5) "locked" else "bad"
    }

    fun askToJoin(deviceId: String, deviceName: String): String = synchronized(lock) {
        val now = System.currentTimeMillis()
        purgeRequests(now)
        val nameKey = deviceName.trim().lowercase()
        val matches = requests.values.filter {
            it.getString("status") == "pending" && (
                it.getString("deviceId") == deviceId ||
                    it.getString("deviceName").trim().lowercase() == nameKey
                )
        }
        if (matches.isNotEmpty()) {
            val keep = matches.first()
            matches.drop(1).forEach { requests.remove(it.getString("id")) }
            keep.put("deviceId", deviceId)
            keep.put("deviceName", deviceName)
            keep.put("expires", now + 120_000)
            return keep.getString("id")
        }
        val id = urlToken(12)
        requests[id] = JSONObject()
            .put("id", id)
            .put("deviceId", deviceId)
            .put("deviceName", deviceName)
            .put("status", "pending")
            .put("expires", now + 120_000)
            .put("token", "")
        id
    }

    fun pendingRequests(): List<JSONObject> = synchronized(lock) {
        val now = System.currentTimeMillis()
        purgeRequests(now)
        val seen = linkedSetOf<String>()
        val unique = mutableListOf<JSONObject>()
        requests.values
            .filter { it.getString("status") == "pending" }
            .sortedByDescending { it.optLong("expires") }
            .forEach { item ->
                val key = item.getString("deviceName").trim().lowercase()
                if (seen.add(key)) unique.add(item)
            }
        unique.sortedBy { it.getString("deviceName") }
    }

    fun decide(id: String, allow: Boolean): String? = synchronized(lock) {
        val now = System.currentTimeMillis()
        purgeRequests(now)
        val item = requests[id] ?: return null
        if (item.getString("status") != "pending") return null
        item.put("status", if (allow) "accepted" else "rejected")
        item.put("expires", now + 90_000)
        item.getString("status")
    }

    fun claim(id: String): Triple<String, JSONObject?, String> = synchronized(lock) {
        val now = System.currentTimeMillis()
        purgeRequests(now)
        val item = requests[id] ?: return Triple("missing", null, "")
        when (item.getString("status")) {
            "pending" -> return Triple("pending", null, "")
            "rejected" -> return Triple("rejected", null, "")
        }
        if (item.optString("token").isEmpty()) item.put("token", issueLocked(item.getString("deviceId"), item.getString("deviceName")))
        val session = JSONObject().put("deviceId", item.getString("deviceId")).put("deviceName", item.getString("deviceName"))
        Triple("accepted", session, item.getString("token"))
    }

    fun touch(deviceId: String, deviceName: String) {
        val joined = synchronized(lock) {
            val fresh = peers[deviceId] == null
            peers[deviceId] = JSONObject()
                .put("deviceId", deviceId)
                .put("deviceName", deviceName)
                .put("local", false)
                .put("seen", System.currentTimeMillis())
            fresh
        }
        if (joined) addNotice(deviceId, deviceName, "$deviceName 已加入")
    }

    fun markLeaving(deviceId: String) = synchronized(lock) {
        peers[deviceId]?.put("bye", System.currentTimeMillis())
    }

    fun depart(deviceId: String) {
        val peer = synchronized(lock) { peers.remove(deviceId) }
        releaseHost(deviceId)
        if (peer != null) addNotice(deviceId, peer.optString("deviceName", "裝置"), peer.optString("deviceName", "裝置") + " 已離開")
    }

    fun sweep() {
        while (true) {
            Thread.sleep(2000)
            val now = System.currentTimeMillis()
            val gone = synchronized(lock) {
                val found = peers.filter { (_, peer) ->
                    val bye = peer.optLong("bye", 0L)
                    val idle = now - peer.optLong("seen")
                    (bye > 0 && now - bye >= 12_000) || idle >= 45_000
                }.keys.toList()
                found.map { id -> peers.remove(id) }
            }
            gone.filterNotNull().forEach { peer ->
                val id = peer.optString("deviceId")
                releaseHost(id)
                val name = peer.optString("deviceName", "裝置")
                addNotice(id, name, "$name 已離開")
            }
        }
    }

    fun peerArray(): JSONArray = synchronized(lock) {
        val now = System.currentTimeMillis()
        val array = JSONArray()
        peers.values.filter { now - it.optLong("seen") < 30_000 }.sortedBy { it.optString("deviceName") }.forEach { peer ->
            array.put(JSONObject().put("deviceId", peer.getString("deviceId")).put("deviceName", peer.getString("deviceName")).put("local", false))
        }
        array
    }

    fun messagesFrom(after: Int, timeoutMs: Long): Pair<JSONArray, Int> {
        val start = maxOf(0, after)
        val deadline = System.currentTimeMillis() + timeoutMs
        synchronized(lock) {
            while (messages.size <= start && System.currentTimeMillis() < deadline) {
                val wait = deadline - System.currentTimeMillis()
                if (wait <= 0) break
                (lock as Object).wait(wait)
            }
            val array = JSONArray()
            for (index in start until messages.size) array.put(JSONObject(messages[index].toString()))
            return array to messages.size
        }
    }

    fun addText(deviceId: String, deviceName: String, text: String) = append(
        JSONObject().put("id", uuid()).put("at", System.currentTimeMillis()).put("deviceId", deviceId).put("deviceName", deviceName).put("kind", "text").put("text", text),
    )

    fun addNotice(deviceId: String, deviceName: String, text: String) = append(
        JSONObject().put("id", uuid()).put("at", System.currentTimeMillis()).put("deviceId", deviceId).put("deviceName", deviceName).put("kind", "notice").put("text", text),
    )

    fun addBlob(deviceId: String, deviceName: String, data: ByteArray, mime: String, filename: String, kind: String): Pair<JSONObject, Int> {
        val mediaId = uuid()
        File(media, "$mediaId.bin").writeBytes(data)
        File(media, "$mediaId.json").writeText(JSONObject().put("mime", mime).put("name", cleanFile(filename)).toString())
        return append(
            JSONObject()
                .put("id", uuid())
                .put("at", System.currentTimeMillis())
                .put("deviceId", deviceId)
                .put("deviceName", deviceName)
                .put("kind", kind)
                .put("text", "")
                .put("mediaId", mediaId)
                .put("mime", mime)
                .put("fileName", cleanFile(filename))
                .put("bytes", data.size),
        )
    }

    fun media(id: String): Triple<ByteArray, String, String>? {
        if (id.length != 32 || id.any { it !in "0123456789abcdef" }) return null
        val blob = File(media, "$id.bin")
        val meta = File(media, "$id.json")
        if (!blob.isFile || !meta.isFile) return null
        val saved = try {
            JSONObject(meta.readText())
        } catch (_: Exception) {
            JSONObject()
        }
        return Triple(blob.readBytes(), saved.optString("mime", "application/octet-stream"), cleanFile(saved.optString("name")))
    }

    private fun append(message: JSONObject): Pair<JSONObject, Int> = synchronized(lock) {
        messagesFile.appendText(message.toString() + "\n")
        messages.add(message)
        (lock as Object).notifyAll()
        message to messages.size
    }

    private fun issueLocked(deviceId: String, deviceName: String): String {
        val token = urlToken(24)
        tokens[token] = JSONObject().put("deviceId", deviceId).put("deviceName", deviceName).put("created", System.currentTimeMillis() / 1000)
        saveHost()
        return token
    }

    private fun hostNameLocked(): String {
        return tokens.values.firstOrNull { it.optString("deviceId") == hostId }?.optString("deviceName").orEmpty()
    }

    private fun rollJoin(now: Long) {
        joinToken = urlToken(9)
        joinExpires = now + 60_000
        code = "%06d".format(Locale.US, SecureRandom().nextInt(1_000_000))
        saveHost()
    }

    private fun purgeRequests(now: Long) {
        requests.entries.removeIf { now >= it.value.optLong("expires") }
    }

    private fun loadHost() {
        val data = if (hostFile.exists()) try {
            JSONObject(hostFile.readText())
        } catch (_: Exception) {
            JSONObject()
        } else JSONObject()
        val saved = data.optString("code")
        code = if (saved.length == 6 && saved.all { it.isDigit() }) saved else "%06d".format(Locale.US, SecureRandom().nextInt(1_000_000))
        hostId = data.optString("hostId")
        val savedTokens = data.optJSONObject("tokens") ?: JSONObject()
        val keys = savedTokens.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            tokens[key] = savedTokens.getJSONObject(key)
        }
        if (data.optString("code") != code) saveHost()
    }

    private fun saveHost() {
        val saved = JSONObject()
        saved.put("code", code)
        saved.put("hostId", hostId)
        val dump = JSONObject()
        tokens.forEach { (key, value) -> dump.put(key, value) }
        saved.put("tokens", dump)
        val temporary = File(root, "host.json.tmp")
        temporary.writeText(saved.toString())
        if (hostFile.exists()) hostFile.delete()
        temporary.renameTo(hostFile)
    }
}

private fun urlToken(bytes: Int): String {
    val raw = ByteArray(bytes)
    SecureRandom().nextBytes(raw)
    return Base64.encodeToString(raw, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
}

private fun uuid(): String {
    val raw = ByteArray(16)
    SecureRandom().nextBytes(raw)
    return raw.joinToString("") { "%02x".format(it) }
}

fun cleanName(name: String): String {
    val text = name.trim().filter { it >= ' ' && it != '\u007f' }.take(24).trim()
    return text.ifBlank { "裝置" }
}

private fun cleanFile(name: String): String {
    val base = name.substringAfterLast('/').substringAfterLast('\\')
    val text = base.trim().filter { it >= ' ' && it !in "\\/:*?\"<>|" }.trimEnd('.').take(120)
    return text.ifBlank { "file" }
}

private fun qrSvg(url: String): String {
    val matrix = com.google.zxing.qrcode.encoder.Encoder.encode(url, com.google.zxing.qrcode.decoder.ErrorCorrectionLevel.H).matrix
    val quiet = 4
    val size = matrix.width + quiet * 2
    val svg = StringBuilder()
    svg.append("""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 $size $size" shape-rendering="crispEdges">""")
    svg.append("""<rect width="100%" height="100%" fill="#ffffff"/>""")
    for (y in 0 until matrix.height) {
        for (x in 0 until matrix.width) {
            if (matrix.get(x, y).toInt() == 1) svg.append("""<rect x="${x + quiet}" y="${y + quiet}" width="1" height="1" fill="#000000"/>""")
        }
    }
    svg.append("</svg>")
    return svg.toString()
}

class PhoneServer(private val context: Context) {
    fun handle(socket: Socket) {
        val input = socket.getInputStream()
        val raw = readHeaders(input)
        val headerText = raw.toString(Charsets.ISO_8859_1)
        val lines = headerText.split("\r\n")
        if (lines.isEmpty() || lines[0].isBlank()) return
        val parts = lines[0].split(" ")
        if (parts.size < 2) return
        val method = parts[0]
        val target = parts[1]
        val headers = linkedMapOf<String, String>()
        lines.drop(1).forEach { line ->
            val split = line.indexOf(':')
            if (split > 0) headers[line.substring(0, split).trim().lowercase()] = line.substring(split + 1).trim()
        }
        val length = headers["content-length"]?.toIntOrNull() ?: 0
        if (length > 32 * 1024 * 1024) {
            write(socket.getOutputStream(), 413, """{"error":"檔案超過 32MB"}""".toByteArray(), "application/json; charset=utf-8", null)
            return
        }
        val body = if (length > 0) readBody(input, length) else ByteArray(0)
        val path = target.substringBefore('?')
        val query = parseQuery(target.substringAfter('?', ""))
        val result = route(method, path, query, headers, body, socket.inetAddress.hostAddress ?: "")
        write(socket.getOutputStream(), result.status, result.body, result.type, result.cookie)
    }

    private fun route(method: String, path: String, query: Map<String, String>, headers: Map<String, String>, body: ByteArray, ip: String): Result {
        val hub = HostRuntime.hub
        if (method == "GET" && path == "/api/session") return session(hub, headers)
        if (method == "GET" && path == "/api/messages") return messages(hub, headers, query)
        if (method == "GET" && path == "/api/peers") return if (require(hub, headers) == null) unauthorized() else json(200, JSONObject().put("peers", hub.peerArray()))
        if (method == "GET" && path == "/api/request") return claim(hub, query["id"].orEmpty())
        if (method == "GET" && path == "/api/host-info") {
            if (requireHost(hub, headers) == null) return if (cookie(headers).let { hub.session(it) } == null) unauthorized() else forbidden()
            return json(200, hub.hostInfo(context))
        }
        if (method == "GET" && path == "/api/qr.svg") {
            if (requireHost(hub, headers) == null) return if (cookie(headers).let { hub.session(it) } == null) unauthorized() else forbidden()
            val svg = hub.qrSvg(context) ?: return json(404, JSONObject().put("error", "目前沒有可分享的網址"))
            return Result(200, svg.toByteArray(), "image/svg+xml", null)
        }
        if (method == "GET" && path.startsWith("/api/media/")) return media(hub, headers, path.removePrefix("/api/media/"), query["ticket"].orEmpty())
        if (method == "GET" && (path == "/" || path == "/index.html" || path == "/host")) return static("index.html")
        if (method == "GET" && path.startsWith("/j/")) {
            val token = path.removePrefix("/j/")
            return if (token.matches(Regex("[A-Za-z0-9_-]{8,32}"))) static("index.html") else json(404, JSONObject().put("error", "找不到"))
        }
        if (method == "GET" && path.trim('/').let { it.isNotEmpty() && '/' !in it && '\\' !in it }) return static(path.trim('/'))
        if (method == "POST" && path == "/api/become-host") return becomeHost(hub, headers, body)
        if (method == "POST" && path == "/api/pair") return pair(hub, ip, headers, body)
        if (method == "POST" && path == "/api/join") return join(hub, body)
        if (method == "POST" && path == "/api/admit") return admit(hub, headers, body)
        if (method == "POST" && path == "/api/messages") return postText(hub, headers, body)
        if (method == "POST" && path == "/api/files") return postFile(hub, headers, body)
        if (method == "POST" && path == "/api/heartbeat") return if (require(hub, headers) == null) unauthorized() else json(200, JSONObject().put("ok", true).put("peers", hub.peerArray()))
        if (method == "POST" && path == "/api/profile") return profile(hub, headers, body)
        if (method == "POST" && path == "/api/rotate-code") {
            if (requireHost(hub, headers) == null) return if (cookie(headers).let { hub.session(it) } == null) unauthorized() else forbidden()
            return json(200, JSONObject().put("code", hub.rotate()))
        }
        if (method == "POST" && path == "/api/goodbye") {
            hub.session(cookie(headers))?.let { hub.markLeaving(it.getString("deviceId")) }
            return json(200, JSONObject().put("ok", true))
        }
        if (method == "POST" && path == "/api/logout") {
            val token = cookie(headers)
            hub.session(token)?.let { hub.depart(it.getString("deviceId")) }
            hub.revoke(token)
            return json(200, JSONObject().put("ok", true), clearCookie())
        }
        return json(404, JSONObject().put("error", "找不到"))
    }

    private fun session(hub: Hub, headers: Map<String, String>): Result {
        val item = hub.session(cookie(headers)) ?: return unauthorized("尚未配對")
        hub.touch(item.getString("deviceId"), item.getString("deviceName"))
        return json(200, JSONObject().put("deviceId", item.getString("deviceId")).put("deviceName", item.getString("deviceName")).put("local", false).put("host", hub.isHost(item)))
    }

    private fun becomeHost(hub: Hub, headers: Map<String, String>, body: ByteArray): Result {
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val existing = hub.session(cookie(headers))
        val deviceId: String
        val deviceName: String
        var token = ""
        if (existing != null) {
            deviceId = existing.getString("deviceId")
            val renamed = if (data.optString("deviceName").isNotBlank()) hub.rename(cookie(headers), data.optString("deviceName")) else null
            deviceName = renamed?.getString("deviceName") ?: existing.getString("deviceName")
        } else {
            val device = device(data) ?: return json(400, JSONObject().put("error", "裝置識別不對"))
            deviceId = device.first
            deviceName = device.second
            token = hub.issue(deviceId, deviceName)
        }
        val taken = hub.claimHost(deviceId)
        if (taken.isNotEmpty()) return json(409, JSONObject().put("error", "$taken 已經是主機"))
        hub.touch(deviceId, deviceName)
        return json(200, JSONObject().put("deviceId", deviceId).put("deviceName", deviceName).put("local", false).put("host", true), if (token.isEmpty()) null else cookieHeader(token))
    }

    private fun pair(hub: Hub, ip: String, headers: Map<String, String>, body: ByteArray): Result {
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val device = device(data) ?: return json(400, JSONObject().put("error", "裝置識別不對"))
        val verdict = hub.assessCode(ip, data.optString("code").trim())
        if (verdict == "ok") {
            val id = hub.askToJoin(device.first, device.second)
            return json(202, JSONObject().put("status", "pending").put("requestId", id).put("deviceName", device.second))
        }
        if (headers["x-lmse-discover"] != "1" && verdict != "locked") {
            val code = data.optString("code").trim()
            val remote = PairDirectory.lookup(code)
            if (remote != null) return json(200, JSONObject().put("status", "switch-host").put("url", remote))
            val lan = findLanHost(code, body)
            if (lan != null) return json(200, JSONObject().put("status", "switch-host").put("url", lan))
        }
        if (verdict == "locked") return json(429, JSONObject().put("error", "嘗試太多次，請約一分鐘後再試"))
        return json(401, JSONObject().put("error", "配對碼不對"))
    }

    private fun findLanHost(code: String, body: ByteArray): String? {
        val sock = try {
            DatagramSocket().also {
                it.broadcast = true
                it.soTimeout = 200
            }
        } catch (_: Exception) {
            return null
        }
        try {
            val payload = "LMSE1 $code\n".toByteArray()
            try {
                sock.send(DatagramPacket(payload, payload.size, InetAddress.getByName("255.255.255.255"), 8766))
            } catch (_: Exception) {
            }
            val deadline = System.currentTimeMillis() + 1200
            val buffer = ByteArray(256)
            while (System.currentTimeMillis() < deadline) {
                val wait = (deadline - System.currentTimeMillis()).toInt().coerceAtLeast(100)
                sock.soTimeout = wait
                val packet = try {
                    DatagramPacket(buffer, buffer.size).also { sock.receive(it) }
                } catch (_: Exception) {
                    continue
                }
                val text = String(packet.data, packet.offset, packet.length, Charsets.UTF_8).trim()
                if (!text.startsWith("LMSE1")) continue
                val host = packet.address?.hostAddress ?: continue
                if (probePair(host, body)) return "http://$host:${HostRuntime.PORT}/"
            }
        } finally {
            sock.close()
        }
        return null
    }

    private fun probePair(host: String, body: ByteArray): Boolean {
        return try {
            val connection = java.net.URL("http://$host:${HostRuntime.PORT}/api/pair").openConnection() as java.net.HttpURLConnection
            connection.requestMethod = "POST"
            connection.doOutput = true
            connection.connectTimeout = 600
            connection.readTimeout = 600
            connection.setRequestProperty("Content-Type", "application/json")
            connection.setRequestProperty("X-Lmse-Discover", "1")
            connection.outputStream.use { it.write(body) }
            val matched = connection.responseCode == 202
            connection.disconnect()
            matched
        } catch (_: Exception) {
            false
        }
    }

    private fun join(hub: Hub, body: ByteArray): Result {
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val device = device(data) ?: return json(400, JSONObject().put("error", "裝置識別不對"))
        if (!hub.acceptJoin(data.optString("token"))) return json(401, JSONObject().put("error", "這個 QR code 已失效，請掃描畫面上的新碼"))
        val id = hub.askToJoin(device.first, device.second)
        return json(202, JSONObject().put("status", "pending").put("requestId", id).put("deviceName", device.second))
    }

    private fun claim(hub: Hub, id: String): Result {
        if (!id.matches(Regex("[A-Za-z0-9_-]{8,32}"))) return json(404, JSONObject().put("error", "找不到這次加入"))
        val (status, session, token) = hub.claim(id)
        if (status == "pending") return json(200, JSONObject().put("status", "pending"))
        if (status == "rejected") return json(403, JSONObject().put("status", "rejected").put("error", "這台裝置沒有允許加入"))
        if (status != "accepted" || session == null || token.isEmpty()) return json(410, JSONObject().put("error", "這次加入已逾時，請再試一次"))
        hub.touch(session.getString("deviceId"), session.getString("deviceName"))
        return json(
            200,
            JSONObject().put("status", "accepted").put("deviceId", session.getString("deviceId")).put("deviceName", session.getString("deviceName")).put("local", false).put("host", false),
            cookieHeader(token),
        )
    }

    private fun admit(hub: Hub, headers: Map<String, String>, body: ByteArray): Result {
        if (requireHost(hub, headers) == null) return if (cookie(headers).let { hub.session(it) } == null) unauthorized() else forbidden()
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val status = hub.decide(data.optString("id"), data.optBoolean("allow")) ?: return json(404, JSONObject().put("error", "這次加入已經結束"))
        return json(200, JSONObject().put("ok", true).put("status", status))
    }

    private fun postText(hub: Hub, headers: Map<String, String>, body: ByteArray): Result {
        val session = require(hub, headers) ?: return unauthorized()
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val text = data.optString("text").replace("\r\n", "\n").replace('\r', '\n')
        if (text.isBlank()) return json(400, JSONObject().put("error", "請輸入文字"))
        if (text.length > 4000) return json(400, JSONObject().put("error", "文字太長"))
        val (message, total) = hub.addText(session.getString("deviceId"), session.getString("deviceName"), text)
        return json(200, JSONObject().put("message", message).put("next", total).put("peers", hub.peerArray()))
    }

    private fun postFile(hub: Hub, headers: Map<String, String>, body: ByteArray): Result {
        val session = require(hub, headers) ?: return unauthorized()
        if (body.isEmpty()) return json(400, JSONObject().put("error", "檔案是空的"))
        val filename = java.net.URLDecoder.decode(headers["x-file-name"].orEmpty(), "UTF-8").ifBlank { "file" }
        val sniffed = sniff(body)
        val mime: String
        val kind: String
        if (sniffed != null) {
            mime = sniffed
            kind = "image"
        } else {
            mime = headers["content-type"]?.substringBefore(';')?.trim().orEmpty().ifBlank { "application/octet-stream" }.take(120)
            kind = "file"
        }
        val (message, total) = hub.addBlob(session.getString("deviceId"), session.getString("deviceName"), body, mime, filename, kind)
        return json(200, JSONObject().put("message", message).put("next", total).put("peers", hub.peerArray()))
    }

    private fun messages(hub: Hub, headers: Map<String, String>, query: Map<String, String>): Result {
        val session = require(hub, headers) ?: return unauthorized()
        val after = query["after"]?.toIntOrNull() ?: 0
        val timeout = if (query["wait"] == "1") 25000L else 0L
        socketWaitSafe()
        val (list, total) = hub.messagesFrom(after, timeout)
        return json(200, JSONObject().put("messages", list).put("next", total).put("peers", hub.peerArray()).put("deviceId", session.optString("deviceId")))
    }

    private fun socketWaitSafe() = Unit

    private fun media(hub: Hub, headers: Map<String, String>, id: String, ticket: String): Result {
        if (ticket.isEmpty() && require(hub, headers) == null) return unauthorized()
        val found = hub.media(id) ?: return json(404, JSONObject().put("error", "找不到照片"))
        return Result(200, found.first, found.second, null)
    }

    private fun profile(hub: Hub, headers: Map<String, String>, body: ByteArray): Result {
        val token = cookie(headers)
        if (hub.session(token) == null) return unauthorized()
        val data = jsonBody(body) ?: return json(400, JSONObject().put("error", "內容不是 JSON"))
        val updated = hub.rename(token, data.optString("deviceName")) ?: return unauthorized()
        hub.touch(updated.getString("deviceId"), updated.getString("deviceName"))
        return json(200, JSONObject().put("deviceId", updated.getString("deviceId")).put("deviceName", updated.getString("deviceName")))
    }

    private fun require(hub: Hub, headers: Map<String, String>): JSONObject? {
        val item = hub.session(cookie(headers)) ?: return null
        hub.touch(item.getString("deviceId"), item.getString("deviceName"))
        return item
    }

    private fun requireHost(hub: Hub, headers: Map<String, String>): JSONObject? {
        val item = require(hub, headers) ?: return null
        return if (hub.isHost(item)) item else null
    }

    private fun static(name: String): Result {
        val type = when {
            name.endsWith(".html") -> "text/html; charset=utf-8"
            name.endsWith(".css") -> "text/css; charset=utf-8"
            name.endsWith(".js") -> "text/javascript; charset=utf-8"
            name.endsWith(".webmanifest") -> "application/manifest+json; charset=utf-8"
            name.endsWith(".svg") -> "image/svg+xml"
            name.endsWith(".png") -> "image/png"
            else -> "application/octet-stream"
        }
        return try {
            context.assets.open("web/$name").use { input -> Result(200, input.readBytes(), type, null) }
        } catch (_: Exception) {
            json(404, JSONObject().put("error", "找不到"))
        }
    }

    private fun device(data: JSONObject): Pair<String, String>? {
        val id = data.optString("deviceId")
        if (!id.matches(Regex("^[A-Za-z0-9_-]{8,64}$"))) return null
        return id to cleanName(data.optString("deviceName"))
    }

    private fun jsonBody(body: ByteArray): JSONObject? = try {
        JSONObject(body.toString(Charsets.UTF_8).ifBlank { "{}" })
    } catch (_: Exception) {
        null
    }

    private fun cookie(headers: Map<String, String>): String {
        val raw = headers["cookie"].orEmpty()
        return raw.split(';').map { it.trim() }.firstOrNull { it.startsWith("lmse_token=") }?.substringAfter('=').orEmpty()
    }

    private fun cookieHeader(token: String) = "lmse_token=$token; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"
    private fun clearCookie() = "lmse_token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    private fun unauthorized(error: String = "請重新配對") = json(401, JSONObject().put("error", error))
    private fun forbidden() = json(403, JSONObject().put("error", "只有主機可以做這件事"))
    private fun json(status: Int, payload: JSONObject, cookie: String? = null) = Result(status, payload.toString().toByteArray(Charsets.UTF_8), "application/json; charset=utf-8", cookie)

    private fun parseQuery(raw: String): Map<String, String> {
        if (raw.isBlank()) return emptyMap()
        return raw.split('&').mapNotNull { part ->
            val key = part.substringBefore('=')
            if (key.isEmpty()) null else java.net.URLDecoder.decode(key, "UTF-8") to java.net.URLDecoder.decode(part.substringAfter('=', ""), "UTF-8")
        }.toMap()
    }

    private fun sniff(data: ByteArray): String? {
        if (data.size >= 3 && data[0] == 0xFF.toByte() && data[1] == 0xD8.toByte() && data[2] == 0xFF.toByte()) return "image/jpeg"
        if (data.size >= 8 && data.copyOfRange(0, 8).contentEquals(byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))) return "image/png"
        if (data.size >= 6) {
            val head = data.copyOfRange(0, 6).toString(Charsets.US_ASCII)
            if (head == "GIF87a" || head == "GIF89a") return "image/gif"
        }
        if (data.size >= 12 && data.copyOfRange(0, 4).toString(Charsets.US_ASCII) == "RIFF" && data.copyOfRange(8, 12).toString(Charsets.US_ASCII) == "WEBP") return "image/webp"
        return null
    }

    private fun readHeaders(input: InputStream): ByteArray {
        val out = ByteArrayOutputStream()
        var matched = 0
        val marker = byteArrayOf(13, 10, 13, 10)
        while (out.size() < 65536) {
            val value = input.read()
            if (value < 0) break
            out.write(value)
            matched = if (value.toByte() == marker[matched]) matched + 1 else if (value.toByte() == marker[0]) 1 else 0
            if (matched == 4) break
        }
        return out.toByteArray().dropLast(4).toByteArray()
    }

    private fun readBody(input: InputStream, length: Int): ByteArray {
        val body = ByteArray(length)
        var offset = 0
        while (offset < length) {
            val count = input.read(body, offset, length - offset)
            if (count < 0) break
            offset += count
        }
        return if (offset == length) body else body.copyOf(offset)
    }

    private fun write(output: OutputStream, status: Int, body: ByteArray, type: String, cookie: String?) {
        val reason = when (status) {
            200 -> "OK"
            202 -> "Accepted"
            400 -> "Bad Request"
            401 -> "Unauthorized"
            403 -> "Forbidden"
            404 -> "Not Found"
            409 -> "Conflict"
            410 -> "Gone"
            413 -> "Payload Too Large"
            429 -> "Too Many Requests"
            else -> "OK"
        }
        val head = StringBuilder()
        head.append("HTTP/1.1 $status $reason\r\n")
        head.append("Content-Type: $type\r\n")
        head.append("Content-Length: ${body.size}\r\n")
        head.append("Cache-Control: no-store\r\n")
        head.append("Connection: close\r\n")
        if (cookie != null) head.append("Set-Cookie: $cookie\r\n")
        head.append("\r\n")
        output.write(head.toString().toByteArray(Charsets.ISO_8859_1))
        output.write(body)
        output.flush()
    }

    private data class Result(val status: Int, val body: ByteArray, val type: String, val cookie: String?)
}
