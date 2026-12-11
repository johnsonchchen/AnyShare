package com.localmessage.senteasily

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.webkit.CookieManager
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.google.android.material.button.MaterialButton
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

class MainActivity : AppCompatActivity() {
    private lateinit var web: WebView
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    private val fileLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val callback = fileCallback
        fileCallback = null
        if (callback == null) return@registerForActivityResult
        val uris = ArrayList<Uri>()
        val clip = result.data?.clipData
        if (result.resultCode == RESULT_OK && clip != null) {
            for (index in 0 until clip.itemCount) {
                clip.getItemAt(index)?.uri?.let { uris.add(it) }
            }
        }
        val single = result.data?.data
        if (uris.isEmpty() && result.resultCode == RESULT_OK && single != null) uris.add(single)
        if (uris.isNotEmpty()) callback.onReceiveValue(uris.take(100).toTypedArray())
        else callback.onReceiveValue(null)
    }

    private val scanLauncher = registerForActivityResult(ScanContract()) { result ->
        val text = result.contents?.trim().orEmpty()
        val url = MainActivity.normalize(text)
        if (url != null) web.loadUrl(url) else if (text.isNotEmpty()) {
            Toast.makeText(this, R.string.bad_url, Toast.LENGTH_SHORT).show()
        }
    }

    private val cameraLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startScan() else Toast.makeText(this, R.string.camera_needed, Toast.LENGTH_SHORT).show()
    }

    private val notifyLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }
    private val locationLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { askNotify() }

    private fun askNotify() {
        if (android.os.Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notifyLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        HostRuntime.ensure(this)
        startForegroundService(Intent(this, HostService::class.java))
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            locationLauncher.launch(Manifest.permission.ACCESS_FINE_LOCATION)
        } else {
            askNotify()
        }
        setContentView(R.layout.activity_chat)
        web = findViewById(R.id.web)
        val settings = web.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.cacheMode = WebSettings.LOAD_NO_CACHE
        settings.mediaPlaybackRequiresUserGesture = false
        settings.allowFileAccess = false
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true)
        web.addJavascriptInterface(DownloadBridge(this), "LmseAndroid")
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val target = request.url?.toString().orEmpty()
                return !(target.startsWith("http://") || target.startsWith("https://"))
            }
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams,
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = filePathCallback
                return try {
                    val intent = fileChooserParams.createIntent()
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    fileLauncher.launch(intent)
                    true
                } catch (_: Exception) {
                    fileCallback = null
                    filePathCallback.onReceiveValue(null)
                    false
                }
            }
        }
        findViewById<MaterialButton>(R.id.home).setOnClickListener { web.loadUrl(localUrl()) }
        findViewById<MaterialButton>(R.id.scan).setOnClickListener { ensureCamera() }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })
        if (savedInstanceState == null) web.loadUrl(localUrl())
    }

    private fun localUrl() = "http://127.0.0.1:${HostRuntime.PORT}/"

    private fun ensureCamera() {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) startScan()
        else cameraLauncher.launch(Manifest.permission.CAMERA)
    }

    private fun startScan() {
        val options = ScanOptions()
        options.setDesiredBarcodeFormats(ScanOptions.QR_CODE)
        options.setPrompt("對準另一台裝置的 QR code")
        options.setBeepEnabled(false)
        options.setOrientationLocked(true)
        scanLauncher.launch(options)
    }

    override fun onDestroy() {
        fileCallback?.onReceiveValue(null)
        fileCallback = null
        if (::web.isInitialized) {
            web.removeJavascriptInterface("LmseAndroid")
            web.destroy()
        }
        super.onDestroy()
    }

    companion object {
        fun normalize(raw: String): String? {
            val text = raw.trim()
            if (!text.startsWith("http://") && !text.startsWith("https://")) return null
            val uri = Uri.parse(text)
            return if (uri.host.isNullOrBlank()) null else text
        }
    }
}
