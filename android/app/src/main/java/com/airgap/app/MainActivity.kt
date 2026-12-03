package com.airgap.app

import android.Manifest
import android.annotation.SuppressLint
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.webkit.PermissionRequest
import org.json.JSONObject
import com.google.zxing.client.android.Intents
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.net.http.SslCertificate
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.DocumentsContract
import android.provider.Settings
import android.util.Log
import android.view.Gravity
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.widget.FrameLayout
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import android.app.PendingIntent
import androidx.webkit.WebViewClientCompat
import com.chaquo.python.Python
import java.security.MessageDigest

class MainActivity : AppCompatActivity() {
    private var webView: WebView? = null
    private var statusView: TextView? = null
    private val handler = Handler(Looper.getMainLooper())
    private var loadAttempt = 0
    private var pageLoaded = false
    private var uiRestored = false
    private var firstLaunch = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var isClosing = false

    var isActivityResumed = false
    /** Opt-in app lock (Settings → Privacy); null until the UI is built. */
    var appLock: AppLock? = null
        private set

    /** True while the main frame is our own https://127.0.0.1 UI (checked by the JS bridge). */
    @Volatile
    var isTrustedPage = false
    private var networkCallback: android.net.ConnectivityManager.NetworkCallback? = null
        private set

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback
        filePathCallback = null
        if (callback == null) return@registerForActivityResult
        // parseResult() only returns one file; with "select multiple" the
        // picker returns them in clipData.
        val clip = result.data?.clipData
        val uris = if (result.resultCode == RESULT_OK && clip != null && clip.itemCount > 0) {
            Array(clip.itemCount) { clip.getItemAt(it).uri }
        } else {
            WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data)
        }
        callback.onReceiveValue(uris)
    }

    private val qrScanLauncher = registerForActivityResult(ScanContract()) { result ->
        val text = result.contents ?: return@registerForActivityResult
        deliverToWeb("onAndroidQrResult", JSONObject.quote(text))
    }

    /** File waiting for the user to pick a save location (Save as… for received files). */
    private var pendingSavePath: String? = null

    private val saveFileLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val source = pendingSavePath
        pendingSavePath = null
        val target = result.data?.data
        if (source == null && result.resultCode == RESULT_OK && target != null) {
            // Activity was recreated and the path lost: drop the empty document.
            Thread {
                try {
                    DocumentsContract.deleteDocument(contentResolver, target)
                } catch (e: Exception) {
                    Log.w(TAG, "Could not delete empty document", e)
                }
                deliverToWeb("onAndroidFileSaved", "false")
            }.start()
            return@registerForActivityResult
        }
        if (source == null || result.resultCode != RESULT_OK || target == null) return@registerForActivityResult
        Thread {
            val ok = try {
                contentResolver.openOutputStream(target)?.use { out ->
                    java.io.File(source).inputStream().use { it.copyTo(out) }
                    true
                } ?: false
            } catch (e: Exception) {
                Log.e(TAG, "Save file failed", e)
                false
            }
            deliverToWeb("onAndroidFileSaved", if (ok) "true" else "false")
        }.start()
    }

    /** "Save all" for an album: the user picks a folder once, every original file is copied in. */
    private var pendingSaveAll: List<JSONObject>? = null
    private val saveAllLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocumentTree()
    ) { tree ->
        val files = pendingSaveAll
        pendingSaveAll = null
        if (tree == null || files == null) return@registerForActivityResult
        Thread {
            var saved = 0
            try {
                val parent = DocumentsContract.buildDocumentUriUsingTree(
                    tree, DocumentsContract.getTreeDocumentId(tree)
                )
                for (f in files) {
                    try {
                        // (A name already there gets " (1)" etc. from the folder's provider.)
                        val doc = DocumentsContract.createDocument(
                            contentResolver, parent,
                            f.optString("mime", "application/octet-stream"),
                            f.optString("filename", "file"),
                        ) ?: continue
                        val ok = contentResolver.openOutputStream(doc)?.use { out ->
                            java.io.File(f.getString("path")).inputStream().use { it.copyTo(out) }
                            true
                        } ?: false
                        if (ok) saved++
                    } catch (e: Exception) {
                        Log.e(TAG, "Saving ${f.optString("filename")} failed", e)
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Save all failed", e)
            }
            deliverToWeb("onAndroidFilesSaved", "$saved, ${files.size}")
        }.start()
    }

    private var pendingWebPermission: PermissionRequest? = null

    private val requestMediaPermissions = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        val request = pendingWebPermission ?: return@registerForActivityResult
        pendingWebPermission = null
        val allowed = request.resources.filter { res ->
            when (res) {
                PermissionRequest.RESOURCE_AUDIO_CAPTURE -> grants[Manifest.permission.RECORD_AUDIO] == true ||
                    hasPermission(Manifest.permission.RECORD_AUDIO)
                PermissionRequest.RESOURCE_VIDEO_CAPTURE -> grants[Manifest.permission.CAMERA] == true ||
                    hasPermission(Manifest.permission.CAMERA)
                else -> false
            }
        }
        if (allowed.isEmpty()) request.deny() else request.grant(allowed.toTypedArray())
    }

    private val requestNotificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { _ ->
        maybeStartForegroundService()
        // Asked only now so the two system prompts do not stack.
        requestStorageAccess()
    }

    private val requestStoragePermissions = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { _ -> }

    private val requestAllFilesAccess = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { _ -> }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        current = java.lang.ref.WeakReference(this)
        AirgapNotifier.ensureChannels(this)
        if (AirgapNotifier.isOurCallIntent(intent) &&
            intent?.getBooleanExtra(AirgapNotifier.EXTRA_INCOMING_CALL, false) == true
        ) {
            setCallScreen(true)
        }
        takeAnswerRequest(intent)
        networkCallback = NetworkWatch.watch(this) {
            deliverToWeb("onNetworkState", NetworkWatch.state(this).toString())
        }
        firstLaunch = savedInstanceState == null
        pendingSavePath = savedInstanceState?.getString(STATE_PENDING_SAVE)

        AirgapApplication.pythonError?.let {
            showFatal("Python failed to start:\n$it")
            return
        }

        if (!Python.isStarted()) {
            showFatal("Python runtime not initialized.\nRestart the app.")
            return
        }

        val root = FrameLayout(this)
        statusView = TextView(this).apply {
            text = "Starting Airgap…"
            setTextColor(0xFF8B93A8.toInt())
            gravity = Gravity.CENTER
            textSize = 14f
            setPadding(48, 48, 48, 48)
        }
        root.addView(statusView)

        webView = WebView(this).also { wv ->
            wv.visibility = android.view.View.GONE
            wv.settings.javaScriptEnabled = true
            wv.settings.domStorageEnabled = true
            // The UI is served over https://127.0.0.1; never load file:// URLs.
            wv.settings.allowFileAccess = false
            wv.settings.allowContentAccess = true  // file picker returns content:// URIs
            wv.settings.databaseEnabled = true
            wv.settings.useWideViewPort = true
            wv.settings.loadWithOverviewMode = true
            wv.settings.mixedContentMode = android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW
            // Remote call audio/video starts from code, not from a tap on the
            // <video>; without this the WebView shows a play button and stays silent.
            wv.settings.mediaPlaybackRequiresUserGesture = false
            // The page (and a call in it) keeps full priority when it isn't on
            // screen: the floating window, another app in front.
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                wv.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false)
            }
            // The app scales to the screen; only the image viewer zooms (in JS).
            wv.settings.setSupportZoom(false)
            wv.settings.builtInZoomControls = false
            wv.settings.displayZoomControls = false
            WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
            // After an app update, drop the WebView's cached copy of the old
            // page, so the new layout shows at once (once per version).
            val prefs = getSharedPreferences("airgap_webview", MODE_PRIVATE)
            if (prefs.getInt("cache_version", -1) != BuildConfig.VERSION_CODE) {
                wv.clearCache(true)
                prefs.edit().putInt("cache_version", BuildConfig.VERSION_CODE).apply()
            }
            wv.addJavascriptInterface(AirgapBridge(this@MainActivity), "AirgapAndroid")
            wv.webChromeClient = object : WebChromeClient() {
                override fun onPermissionRequest(request: PermissionRequest) {
                    // Only our own local UI may use the camera/microphone (QR + calls).
                    if (request.origin.host != "127.0.0.1") {
                        request.deny()
                        return
                    }
                    runOnUiThread {
                        val needed = mutableListOf<String>()
                        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE in request.resources &&
                            !hasPermission(Manifest.permission.RECORD_AUDIO)
                        ) needed.add(Manifest.permission.RECORD_AUDIO)
                        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE in request.resources &&
                            !hasPermission(Manifest.permission.CAMERA)
                        ) needed.add(Manifest.permission.CAMERA)
                        if (needed.isEmpty()) {
                            request.grant(request.resources.filter {
                                it == PermissionRequest.RESOURCE_AUDIO_CAPTURE ||
                                    it == PermissionRequest.RESOURCE_VIDEO_CAPTURE
                            }.toTypedArray())
                        } else {
                            pendingWebPermission?.deny()
                            pendingWebPermission = request
                            requestMediaPermissions.launch(needed.toTypedArray())
                        }
                    }
                }

                override fun onShowFileChooser(
                    webView: WebView,
                    filePathCallback: ValueCallback<Array<Uri>>,
                    fileChooserParams: FileChooserParams
                ): Boolean {
                    this@MainActivity.filePathCallback?.onReceiveValue(null)
                    this@MainActivity.filePathCallback = filePathCallback
                    return try {
                        fileChooserLauncher.launch(fileChooserParams.createIntent())
                        true
                    } catch (e: Exception) {
                        Log.e(TAG, "File chooser failed", e)
                        this@MainActivity.filePathCallback = null
                        false
                    }
                }
            }
            wv.webViewClient = object : WebViewClientCompat() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val uri = request.url
                    if (uri.host == "127.0.0.1" && uri.scheme == "https") return false
                    // Never load outside pages inside the privileged app WebView.
                    if (uri.scheme == "http" || uri.scheme == "https") {
                        try {
                            startActivity(Intent(Intent.ACTION_VIEW, uri))
                        } catch (e: Exception) {
                            Log.w(TAG, "No app to open $uri", e)
                        }
                    }
                    return true
                }

                override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
                    isTrustedPage = isOurUrl(url)
                    super.onPageStarted(view, url, favicon)
                }

                override fun onPageFinished(view: WebView, url: String) {
                    isTrustedPage = isOurUrl(url)
                    if (isClosing || isFinishing || url == "about:blank") return
                    pageLoaded = true
                    deliverAnswer()
                    loadAttempt = 0
                    handler.removeCallbacks(loadRetryRunnable)
                    view.evaluateJavascript(
                        "document.documentElement.classList.add('android-app');" +
                            "document.getElementById('stat-cpu')?.classList.add('hidden');" +
                            "if(window.applyMobileLayout)window.applyMobileLayout('android');",
                        null
                    )
                    statusView?.visibility = android.view.View.GONE
                    if (appLock?.locked != true) view.visibility = android.view.View.VISIBLE
                    maybeStartForegroundService()
                }

                override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
                    if (isClosing || isFinishing) {
                        handler.cancel()
                        return
                    }
                    val host = android.net.Uri.parse(error.url).host
                    if ((host == "127.0.0.1" || host == "localhost") && isOurCertificate(error)) {
                        handler.proceed()
                    } else {
                        Log.w(TAG, "Rejected TLS certificate for ${error.url}")
                        handler.cancel()
                    }
                }

                @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
                override fun onReceivedError(
                    view: WebView,
                    errorCode: Int,
                    description: String?,
                    failingUrl: String?
                ) {
                    if (isClosing || isFinishing) {
                        view.stopLoading()
                        return
                    }
                    super.onReceivedError(view, errorCode, description, failingUrl)
                }
            }
            root.addView(wv)
        }
        setContentView(root)
        appLock = AppLock(this, root)
        NfcPairing.listener = { result ->
            if (!result.contains("\"error\"")) {
                vibrate(longArrayOf(0, 60, 80, 60))
                runOnUiThread { stopNfcReader() }
            }
            deliverToWeb("onAndroidNfcResult", JSONObject.quote(result))
        }

        if (savedInstanceState != null) {
            webView?.restoreState(savedInstanceState)
            val url = webView?.url
            if (!url.isNullOrBlank() && url != "about:blank") {
                uiRestored = true
                pageLoaded = true
                if (appLock?.locked != true) webView?.visibility = android.view.View.VISIBLE
                statusView?.visibility = android.view.View.GONE
            }
        }

        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    if (appLock?.locked == true) {
                        moveTaskToBack(true)
                        return
                    }
                    val wv = webView ?: run {
                        moveTaskToBack(true)
                        return
                    }
                    wv.evaluateJavascript(
                        "(function(){return window.androidNavigateBack" +
                            "?!!window.androidNavigateBack():false;})()"
                    ) { result ->
                        if (result != "true") {
                            // On the main screen: go to the background like other
                            // messengers instead of closing the app (the node keeps
                            // running and reopening is instant).
                            moveTaskToBack(true)
                        }
                    }
                }
            }
        )

        beginServerStartup()
        if (!requestNotificationIfNeeded()) requestStorageAccess()
    }

    fun postAlertNotification(title: String, body: String, tag: String) {
        if (isClosing || isFinishing) return
        if (isActivityResumed) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        AirgapNotifier.postAlert(this, title, body, tag)
    }

    /** Optional storage access; asked on a fresh launch only, and the settings screen just once. */
    private fun requestStorageAccess() {
        if (!firstLaunch || isClosing) return
        firstLaunch = false

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
            if (!Environment.isExternalStorageManager() && !prefs.getBoolean(PREF_ALL_FILES_ASKED, false)) {
                prefs.edit().putBoolean(PREF_ALL_FILES_ASKED, true).apply()
                try {
                    requestAllFilesAccess.launch(
                        Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION).apply {
                            data = Uri.parse("package:$packageName")
                        }
                    )
                } catch (e: Exception) {
                    Log.w(TAG, "All files access screen unavailable", e)
                }
            }
            return
        }

        val needed = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.READ_EXTERNAL_STORAGE
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            needed.add(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.WRITE_EXTERNAL_STORAGE
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            needed.add(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        }
        if (needed.isNotEmpty()) {
            requestStoragePermissions.launch(needed.toTypedArray())
        }
    }

    private fun beginServerStartup() {
        startPythonServer()
        if (uiRestored && isServerReady()) {
            maybeStartForegroundService()
            return
        }
        waitForServerThenLoad()
    }

    private fun startPythonServer() {
        val app = AirgapApplication.instance ?: return
        app.ensurePythonServer { msg -> handler.post { showFatal("Server start failed:\n$msg") } }
    }

    private fun waitForServerThenLoad() {
        Thread {
            try {
                val py = Python.getInstance()
                var waited = 0
                while (waited < 90000) {
                    val ready = py.getModule("airgap.app")
                        .callAttr("is_android_server_ready")
                        .toBoolean()
                    if (ready) {
                        val port = py.getModule("airgap.app")
                            .callAttr("get_android_web_port")
                            .toInt()
                        handler.post {
                            statusView?.text = "Loading UI on port $port…"
                            scheduleLoad(400)
                        }
                        return@Thread
                    }
                    Thread.sleep(250)
                    waited += 250
                }
                handler.post {
                    showFatal(
                        "Airgap server did not start within 90 seconds.\n" +
                            "Check logcat for Airgap tag."
                    )
                }
            } catch (e: Exception) {
                Log.e(TAG, "Server wait failed", e)
                handler.post { showFatal("Failed to reach server:\n${e.message}") }
            }
        }.apply { name = "airgap-wait"; start() }
    }

    /** Returns true if the prompt was shown (its callback continues startup). */
    private fun requestNotificationIfNeeded(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return false
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            requestNotificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            return true
        }
        return false
    }

    private fun maybeStartForegroundService() {
        // The service clears this if startForeground failed, so a later call retries.
        if (AirgapService.running) return
        try {
            val serviceIntent = Intent(this, AirgapService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                ContextCompat.startForegroundService(this, serviceIntent)
            } else {
                startService(serviceIntent)
            }
        } catch (e: Exception) {
            Log.w(TAG, "Foreground service not started (UI still works)", e)
        }
    }

    private val loadUiRunnable = Runnable { loadWebUi() }
    private val loadRetryRunnable = Runnable {
        if (isClosing || pageLoaded) return@Runnable
        val wv = webView ?: return@Runnable
        if (wv.visibility == android.view.View.VISIBLE) return@Runnable
        Log.w(TAG, "Web UI not ready yet, retrying…")
        scheduleLoad(2000)
    }

    private fun scheduleLoad(delayMs: Long) {
        if (isClosing) return
        handler.removeCallbacks(loadUiRunnable)
        handler.removeCallbacks(loadRetryRunnable)
        handler.postDelayed(loadUiRunnable, delayMs)
    }

    private fun loadWebUi() {
        if (isClosing) return
        val wv = webView ?: return
        if (!isServerReady()) {
            waitForServerThenLoad()
            return
        }
        loadAttempt++
        if (loadAttempt > 12) {
            showFatal("Cannot reach Airgap web UI on port ${resolvePort()}.")
            return
        }
        pageLoaded = false
        handler.removeCallbacks(loadRetryRunnable)
        val port = resolvePort()
        val base = "https://127.0.0.1:$port/"
        val token = try {
            Python.getInstance().getModule("airgap.app").callAttr("get_android_web_token").toString()
        } catch (e: Exception) {
            Log.e(TAG, "Could not read web token", e)
            ""
        }
        Log.i(TAG, "Loading $base (attempt $loadAttempt)")
        statusView?.text = "Connecting to $base …"
        wv.loadUrl(if (token.isNotEmpty()) "$base?token=${Uri.encode(token)}" else base)
        handler.postDelayed(loadRetryRunnable, 5000)
    }

    private fun hasPermission(permission: String): Boolean =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    /** App lock: hide the chats completely (no touch, keyboard or screen
     *  reader input reaches them) or show them again. */
    fun setContentHidden(hidden: Boolean) {
        val wv = webView ?: return
        if (hidden) {
            val imm = getSystemService(INPUT_METHOD_SERVICE) as android.view.inputmethod.InputMethodManager
            imm.hideSoftInputFromWindow(wv.windowToken, 0)
            wv.clearFocus()
            wv.visibility = android.view.View.INVISIBLE
            wv.importantForAccessibility = android.view.View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
        } else {
            wv.importantForAccessibility = android.view.View.IMPORTANT_FOR_ACCESSIBILITY_AUTO
            if (pageLoaded) wv.visibility = android.view.View.VISIBLE
        }
    }

    /** Wi-Fi settings: tapping the network there opens its sign-in page. */
    fun openWifiSettings() {
        try {
            startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
        } catch (_: Exception) {
        }
    }

    /** Call a global JS callback in the UI with an already-encoded JS argument. */
    fun deliverToWeb(function: String, jsArg: String) {
        runOnUiThread {
            webView?.evaluateJavascript(
                "window.$function && window.$function($jsArg);",
                null
            )
        }
    }

    // ── Pairing: QR scanner, share sheet, NFC reader mode ──

    fun launchQrScanner() {
        val options = ScanOptions()
            .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
            .setPrompt("Scan the Airgap code on the other device")
            .setBeepEnabled(false)
            .setOrientationLocked(false)
            .setCaptureActivity(QrScanActivity::class.java)
            .addExtra(Intents.Scan.SCAN_TYPE, Intents.Scan.MIXED_SCAN) // light or dark codes
            .addExtra("TRY_HARDER", true)
        try {
            qrScanLauncher.launch(options)
        } catch (e: Exception) {
            Log.e(TAG, "QR scanner failed", e)
        }
    }

    /** Ask where to save a transfer's file, then copy it there. Returns "" or an error. */
    fun saveTransferFile(transferId: String): String =
        saveWithPicker("android_transfer_file", transferId)

    /** Several received files (an album): look each up, then ask for a folder once. */
    fun saveTransferFiles(idsJson: String): String {
        val ids = try {
            org.json.JSONArray(idsJson)
        } catch (e: Exception) {
            return "Could not save the files"
        }
        val files = mutableListOf<JSONObject>()
        val py = Python.getInstance().getModule("airgap.app")
        for (i in 0 until minOf(ids.length(), 200)) {
            try {
                val info = JSONObject(py.callAttr("android_transfer_file", ids.getString(i)).toString())
                if (!info.has("error")) files.add(info)
            } catch (e: Exception) {
                Log.w(TAG, "File lookup failed", e)
            }
        }
        if (files.isEmpty()) return "Those files aren't ready yet"
        runOnUiThread {
            pendingSaveAll = files
            try {
                saveAllLauncher.launch(null)
            } catch (e: Exception) {
                pendingSaveAll = null
                Log.e(TAG, "No folder picker", e)
                deliverToWeb("onAndroidFilesSaved", "0, ${files.size}")
            }
        }
        return ""
    }

    /** Ask where to save the encrypted backup, then copy it there. */
    fun saveBackupFile(filename: String): String =
        saveWithPicker("android_backup_file", filename)

    /** Look the file up in Python (``pyFunction(arg)``), then "Save as". */
    private fun saveWithPicker(pyFunction: String, arg: String): String {
        val info = try {
            JSONObject(
                Python.getInstance().getModule("airgap.app")
                    .callAttr(pyFunction, arg).toString()
            )
        } catch (e: Exception) {
            Log.e(TAG, "File lookup failed", e)
            return "Could not open that file"
        }
        if (info.has("error")) return info.getString("error")
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = info.optString("mime", "application/octet-stream")
            putExtra(Intent.EXTRA_TITLE, info.optString("filename", "file"))
        }
        runOnUiThread {
            pendingSavePath = info.getString("path")
            try {
                saveFileLauncher.launch(intent)
            } catch (e: Exception) {
                pendingSavePath = null
                Log.e(TAG, "No document picker", e)
                deliverToWeb("onAndroidFileSaved", "false")
            }
        }
        return ""
    }

    /** Start fresh: a new process reads the restored data from disk. */
    fun restartApp() {
        val launch = packageManager.getLaunchIntentForPackage(packageName) ?: return
        startActivity(Intent.makeRestartActivityTask(launch.component))
        stopService(Intent(this, AirgapService::class.java))
        Runtime.getRuntime().exit(0)
    }

    // ── Call audio: route like a phone call (earpiece / speaker) ──

    private var callAudioActive = false
    private var callSpeakerWanted = false
    private var callDeviceCallback: android.media.AudioDeviceCallback? = null

    /**
     * During a call, while the call screen is in front: something close to the
     * proximity sensor (your ear, a hand) turns the screen off like the phone
     * app does, so an ear or cheek can't end the call, go home or open the
     * notifications. Two ways, as phones differ: the system's proximity
     * screen-off lock, and our own reading of the sensor (a black, untouchable
     * screen with the system bars hidden) for phones whose lock doesn't work.
     */
    private var proximityLock: android.os.PowerManager.WakeLock? = null
    private var proximityListener: android.hardware.SensorEventListener? = null
    private var proximityCover: android.view.View? = null
    private var appVisible = false

    private fun updateProximityGuard() {
        val inPip = Build.VERSION.SDK_INT >= Build.VERSION_CODES.N && isInPictureInPictureMode
        val on = callAudioActive && appVisible && !inPip
        try {
            val pm = getSystemService(POWER_SERVICE) as android.os.PowerManager
            val level = android.os.PowerManager.PROXIMITY_SCREEN_OFF_WAKE_LOCK
            if (on && pm.isWakeLockLevelSupported(level)) {
                val lock = proximityLock ?: pm.newWakeLock(level, "Airgap:call-proximity").also {
                    it.setReferenceCounted(false)
                    proximityLock = it
                }
                if (!lock.isHeld) lock.acquire(6 * 60 * 60 * 1000L)  // (released when the call ends)
            } else {
                proximityLock?.let {
                    // The screen comes back once the phone leaves your ear.
                    if (it.isHeld) it.release(android.os.PowerManager.RELEASE_FLAG_WAIT_FOR_NO_PROXIMITY)
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Proximity screen lock failed", e)
        }
        val sm = getSystemService(SENSOR_SERVICE) as android.hardware.SensorManager
        if (on && proximityListener == null) {
            val sensor = sm.getDefaultSensor(android.hardware.Sensor.TYPE_PROXIMITY) ?: return
            val listener = object : android.hardware.SensorEventListener {
                override fun onSensorChanged(event: android.hardware.SensorEvent) {
                    // "Near": below the sensor's range (many report only 0 or max), at most 5 cm.
                    val d = event.values.firstOrNull() ?: return
                    showProximityCover(d < minOf(sensor.maximumRange, 5f))
                }
                override fun onAccuracyChanged(s: android.hardware.Sensor?, accuracy: Int) {}
            }
            sm.registerListener(listener, sensor, android.hardware.SensorManager.SENSOR_DELAY_NORMAL)
            proximityListener = listener
        } else if (!on) {
            proximityListener?.let { sm.unregisterListener(it) }
            proximityListener = null
            showProximityCover(false)
        }
    }

    private fun showProximityCover(near: Boolean) {
        val decor = window.decorView as? android.view.ViewGroup ?: return
        val controller = androidx.core.view.WindowCompat.getInsetsController(window, decor)
        if (near) {
            if (proximityCover != null) return
            deliverToWeb("airgapOnNear", "true")  // (the page hides its videos too)
            val cover = android.view.View(this).apply {
                setBackgroundColor(0xFF000000.toInt())
                isClickable = true
                setOnTouchListener { _, _ -> true }  // (an ear presses nothing)
            }
            decor.addView(cover, android.view.ViewGroup.LayoutParams(
                android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                android.view.ViewGroup.LayoutParams.MATCH_PARENT,
            ))
            proximityCover = cover
            window.attributes = window.attributes.apply { screenBrightness = 0f }
            // Status and navigation bars hidden: a swipe only shows them for a
            // moment instead of opening the notifications or going home.
            controller.systemBarsBehavior =
                androidx.core.view.WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            controller.hide(androidx.core.view.WindowInsetsCompat.Type.systemBars())
        } else {
            val cover = proximityCover ?: return
            deliverToWeb("airgapOnNear", "false")
            decor.removeView(cover)
            proximityCover = null
            window.attributes = window.attributes.apply {
                screenBrightness = android.view.WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
            }
            controller.show(androidx.core.view.WindowInsetsCompat.Type.systemBars())
            // Some phones reset the call's audio route while the screen was off.
            if (callAudioActive) handler.postDelayed(reapplyCallRoute, 300)
        }
    }

    // ── Calls when you leave the app: the call notification, and a video
    // call in a small floating window (picture-in-picture), like Maps does ──

    private var callInfoActive = false
    private var callInfoVideo = false

    fun setCallInfo(active: Boolean, video: Boolean, name: String) {
        callInfoActive = active
        callInfoVideo = active && video
        AirgapService.setCall(this, active, video, name)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            try {
                setPictureInPictureParams(pipParams())
            } catch (e: Exception) {
                Log.w(TAG, "Picture-in-picture not available", e)
            }
            if (!active && isInPictureInPictureMode) moveTaskToBack(true)  // (call over)
        }
    }

    @androidx.annotation.RequiresApi(Build.VERSION_CODES.O)
    private fun pipParams(): android.app.PictureInPictureParams {
        val hangUp = PendingIntent.getService(
            this, 9505,
            Intent(this, AirgapService::class.java).setAction(AirgapService.ACTION_HANGUP_CALL),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val action = android.app.RemoteAction(
            android.graphics.drawable.Icon.createWithResource(this, R.drawable.ic_notification),
            "Hang up", "Hang up", hangUp
        )
        val b = android.app.PictureInPictureParams.Builder()
            .setAspectRatio(android.util.Rational(9, 16))
            .setActions(listOf(action))
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            // Swiping home during a video call shrinks it into the window by itself.
            b.setAutoEnterEnabled(callInfoVideo)
            b.setSeamlessResizeEnabled(false)
        }
        return b.build()
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        // (Android 8-11; 12+ enters it by itself, see setAutoEnterEnabled.)
        if (callInfoVideo && Build.VERSION.SDK_INT in Build.VERSION_CODES.O until Build.VERSION_CODES.S &&
            !isInPictureInPictureMode
        ) {
            try {
                enterPictureInPictureMode(pipParams())
            } catch (e: Exception) {
                Log.w(TAG, "Picture-in-picture not entered", e)
            }
        }
    }

    override fun onPictureInPictureModeChanged(isInPip: Boolean, newConfig: android.content.res.Configuration) {
        super.onPictureInPictureModeChanged(isInPip, newConfig)
        if (isInPip) {
            // The call keeps playing in the window (nothing paused), and Android
            // is reminded the microphone/camera stay in use (the window is visible).
            webView?.onResume()
            webView?.resumeTimers()
            if (callInfoActive) AirgapService.reapplyCall()
        }
        deliverToWeb("airgapOnPip", if (isInPip) "true" else "false")
        updateProximityGuard()
    }
    private val reapplyCallRoute = Runnable {
        if (callAudioActive) applyCallRoute(getSystemService(AUDIO_SERVICE) as android.media.AudioManager)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (AirgapNotifier.isOurCallIntent(intent) &&
            intent.getBooleanExtra(AirgapNotifier.EXTRA_INCOMING_CALL, false)
        ) setCallScreen(true)
        takeAnswerRequest(intent)
    }

    /** "Answer" on the call notification: answer in the page (now, or once it has loaded). */
    private var answerPending = false

    private fun takeAnswerRequest(intent: Intent?) {
        if (intent?.getBooleanExtra(AirgapNotifier.EXTRA_ANSWER_CALL, false) != true) return
        if (!AirgapNotifier.isOurCallIntent(intent)) return  // (another app can't answer for you)
        intent.removeExtra(AirgapNotifier.EXTRA_ANSWER_CALL)  // not again after a rotation
        AirgapNotifier.stopRinging(this)
        answerPending = true
        if (pageLoaded) deliverAnswer()
    }

    private fun deliverAnswer() {
        if (!answerPending) return
        answerPending = false
        deliverToWeb("onAndroidAnswerCall", "")
    }

    /**
     * While a call rings or runs, the app may show over the lock screen and
     * wake the display (like the phone app). Turned off again when the call
     * ends, so chats are never shown on a locked phone.
     */
    fun setCallScreen(on: Boolean) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(on)
            setTurnScreenOn(on)
        } else {
            @Suppress("DEPRECATION")
            val flags = android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
            if (on) window.addFlags(flags) else window.clearFlags(flags)
        }
        if (!on) AirgapNotifier.stopRinging(this)
    }

    fun setCallAudio(active: Boolean, speaker: Boolean) {
        val am = getSystemService(AUDIO_SERVICE) as android.media.AudioManager
        try {
            if (!active) {
                if (!callAudioActive) return
                callAudioActive = false
                updateProximityGuard()
                handler.removeCallbacks(reapplyCallRoute)
                callDeviceCallback?.let { am.unregisterAudioDeviceCallback(it) }
                callDeviceCallback = null
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    am.clearCommunicationDevice()
                }
                @Suppress("DEPRECATION")
                am.isSpeakerphoneOn = false
                am.mode = android.media.AudioManager.MODE_NORMAL
                volumeControlStream = android.media.AudioManager.USE_DEFAULT_STREAM_TYPE
                window.clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                return
            }
            callAudioActive = true
            callSpeakerWanted = speaker
            updateProximityGuard()
            volumeControlStream = android.media.AudioManager.STREAM_VOICE_CALL
            window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            applyCallRoute(am)
            // The WebView's WebRTC audio opens its output stream when the remote
            // audio starts playing and some phones reset the route then; apply
            // it again shortly after, and whenever a headset comes or goes.
            handler.removeCallbacks(reapplyCallRoute)
            handler.postDelayed(reapplyCallRoute, 700)
            handler.postDelayed(reapplyCallRoute, 2500)
            if (callDeviceCallback == null) {
                val cb = object : android.media.AudioDeviceCallback() {
                    override fun onAudioDevicesAdded(added: Array<out android.media.AudioDeviceInfo>?) {
                        handler.postDelayed(reapplyCallRoute, 300)
                    }
                    override fun onAudioDevicesRemoved(removed: Array<out android.media.AudioDeviceInfo>?) {
                        handler.postDelayed(reapplyCallRoute, 300)
                    }
                }
                am.registerAudioDeviceCallback(cb, handler)
                callDeviceCallback = cb
            }
        } catch (e: Exception) {
            Log.w(TAG, "Call audio routing failed", e)
        }
    }

    /** Earpiece (or headset) vs loudspeaker. Uses setCommunicationDevice on
     *  Android 12+, falling back to setSpeakerphoneOn where a phone refuses it. */
    private fun applyCallRoute(am: android.media.AudioManager) {
        val speaker = callSpeakerWanted
        try {
            if (am.mode != android.media.AudioManager.MODE_IN_COMMUNICATION) {
                am.mode = android.media.AudioManager.MODE_IN_COMMUNICATION
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val devices = am.availableCommunicationDevices
                val headset = devices.firstOrNull {
                    it.type == android.media.AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
                        it.type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                        it.type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
                        it.type == android.media.AudioDeviceInfo.TYPE_USB_HEADSET ||
                        it.type == android.media.AudioDeviceInfo.TYPE_BLE_HEADSET
                }
                val wanted = if (speaker) android.media.AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                else android.media.AudioDeviceInfo.TYPE_BUILTIN_EARPIECE
                val target = if (!speaker && headset != null) headset
                else devices.firstOrNull { it.type == wanted }
                val ok = target != null && am.setCommunicationDevice(target) &&
                    am.communicationDevice?.type == target.type
                if (!ok) {
                    Log.w(TAG, "setCommunicationDevice(${target?.type}) refused — using speakerphone switch")
                    am.clearCommunicationDevice()
                    @Suppress("DEPRECATION")
                    am.isSpeakerphoneOn = speaker
                }
            } else {
                @Suppress("DEPRECATION")
                am.isSpeakerphoneOn = speaker
            }
        } catch (e: Exception) {
            Log.w(TAG, "Call audio routing failed", e)
        }
    }

    /**
     * Copy a chat picture to the clipboard. The clipboard holds a link, not the
     * picture: a copy in this app's cache, shared through its FileProvider with
     * the app it's pasted into (read-only, for that paste). The previous copy
     * is deleted each time.
     */
    fun copyTransferImage(transferId: String): Boolean {
        val info = try {
            JSONObject(
                Python.getInstance().getModule("airgap.app")
                    .callAttr("android_transfer_file", transferId).toString()
            )
        } catch (e: Exception) {
            Log.w(TAG, "Picture lookup failed", e)
            return false
        }
        if (info.has("error") || !info.optString("mime").startsWith("image/")) return false
        return try {
            val dir = java.io.File(cacheDir, "clipboard").apply { mkdirs() }
            dir.listFiles()?.forEach { it.delete() }
            val ext = info.optString("filename").substringAfterLast('.', "")
                .filter { it.isLetterOrDigit() }.take(8).ifEmpty { "jpg" }
            val copy = java.io.File(dir, "picture.$ext")
            java.io.File(info.getString("path")).copyTo(copy, overwrite = true)
            val uri = androidx.core.content.FileProvider.getUriForFile(this, "$packageName.files", copy)
            val cm = getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager
            val clip = android.content.ClipData.newUri(contentResolver, "Airgap", uri)
            if (Build.VERSION.SDK_INT >= 33) {
                clip.description.extras = android.os.PersistableBundle().apply {
                    putBoolean(android.content.ClipDescription.EXTRA_IS_SENSITIVE, true)
                }
            }
            cm.setPrimaryClip(clip)
            true
        } catch (e: Exception) {
            Log.w(TAG, "Copy picture failed", e)
            false
        }
    }

    /**
     * Install the update downloaded and verified by Python (the release
     * signature on SHA256SUMS and the APK's checksum): the system installer
     * shows it, and refuses it unless it's signed with this app's key.
     * Returns "" or a message for the user.
     */
    fun installUpdate(): String {
        val info = try {
            JSONObject(Python.getInstance().getModule("airgap.app").callAttr("android_update_file").toString())
        } catch (e: Exception) {
            Log.e(TAG, "Update lookup failed", e)
            return "Could not open the update"
        }
        if (info.has("error")) return info.getString("error")
        val file = java.io.File(info.getString("path"))
        val updates = java.io.File(filesDir, "updates").canonicalPath + java.io.File.separator
        if (!file.canonicalPath.startsWith(updates) || !file.isFile) return "Could not open the update"
        if (Build.VERSION.SDK_INT >= 26 && !packageManager.canRequestPackageInstalls()) {
            runOnUiThread {
                try {
                    startActivity(
                        Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
                    )
                } catch (e: Exception) {
                    Log.w(TAG, "No install-permission screen", e)
                }
            }
            return "Allow Airgap to install apps, then tap Update again"
        }
        return try {
            val uri = androidx.core.content.FileProvider.getUriForFile(this, "$packageName.files", file)
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            runOnUiThread { startActivity(intent) }
            ""
        } catch (e: Exception) {
            Log.e(TAG, "Could not start the installer", e)
            "Could not start the installer"
        }
    }

    fun copyText(text: String): Boolean = try {
        val cm = getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager
        val clip = android.content.ClipData.newPlainText("Airgap", text)
        // Messages are private: keep them out of the keyboard's clipboard
        // preview and history (Android 13+).
        if (Build.VERSION.SDK_INT >= 33) {
            clip.description.extras = android.os.PersistableBundle().apply {
                putBoolean(android.content.ClipDescription.EXTRA_IS_SENSITIVE, true)
            }
        }
        cm.setPrimaryClip(clip)
        true
    } catch (e: Exception) {
        Log.w(TAG, "Copy to clipboard failed", e)
        false
    }

    fun shareText(title: String, text: String) {
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
        }
        startActivity(Intent.createChooser(send, title))
    }

    fun isNfcAvailable(): Boolean = NfcAdapter.getDefaultAdapter(this) != null

    // NFC tap-to-pair. Two phones cannot both be readers at once, so while the
    // Pair screen is open each phone randomly alternates between reading
    // (reader mode) and being read (host card emulation). Held back to back,
    // the phones line up within a second or two and swap contact cards.
    private var nfcAuto = false
    private var nfcWanted = false  // the Pair screen asked for scanning; survives onPause
    @Volatile private var nfcExchanging = false
    private var nfcReaderOn = false
    private val nfcRandom = java.util.Random()
    private val nfcCycle = object : Runnable {
        override fun run() {
            if (!nfcAuto) return
            if (!nfcExchanging) {
                if (nfcReaderOn) disableReader() else enableReader()
            }
            handler.postDelayed(this, 500L + nfcRandom.nextInt(600))
        }
    }

    private fun enableReader() {
        val adapter = NfcAdapter.getDefaultAdapter(this) ?: return
        try {
            adapter.enableReaderMode(
                this,
                { tag: Tag -> onNfcTag(tag) },
                NfcAdapter.FLAG_READER_NFC_A or NfcAdapter.FLAG_READER_NFC_B or
                    NfcAdapter.FLAG_READER_SKIP_NDEF_CHECK or NfcAdapter.FLAG_READER_NO_PLATFORM_SOUNDS,
                null
            )
            nfcReaderOn = true
        } catch (e: Exception) {
            Log.w(TAG, "enableReaderMode failed", e)
        }
    }

    private fun disableReader() {
        try {
            NfcAdapter.getDefaultAdapter(this)?.disableReaderMode(this)
        } catch (_: Exception) { /* ignore */ }
        nfcReaderOn = false
    }

    private fun onNfcTag(tag: Tag) {
        nfcExchanging = true
        try {
            val result = NfcPairing.exchangeAsReader(tag)
            val json = try { JSONObject(result) } catch (_: Exception) { JSONObject() }
            if (json.optBoolean("retry", false) && nfcAuto) return  // keep cycling quietly
            if (!json.has("error")) {
                vibrate(longArrayOf(0, 60, 80, 60))
                runOnUiThread { stopNfcReader() }
            }
            deliverToWeb("onAndroidNfcResult", JSONObject.quote(result))
        } finally {
            nfcExchanging = false
        }
    }

    fun vibrate(pattern: LongArray) {
        try {
            val vib = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                (getSystemService(android.os.VibratorManager::class.java))?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                getSystemService(android.content.Context.VIBRATOR_SERVICE) as? android.os.Vibrator
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vib?.vibrate(android.os.VibrationEffect.createWaveform(pattern, -1))
            } else {
                @Suppress("DEPRECATION")
                vib?.vibrate(pattern, -1)
            }
        } catch (_: Exception) { /* no vibrator */ }
    }

    /**
     * Start automatic NFC pairing. Returns "ok", "off" (NFC disabled) or
     * "missing" (no NFC hardware).
     */
    fun startNfcReader(): String {
        val adapter = NfcAdapter.getDefaultAdapter(this) ?: return "missing"
        if (!adapter.isEnabled) return "off"
        runOnUiThread {
            nfcWanted = true
            startNfcCycle()
        }
        return "ok"
    }

    private fun startNfcCycle() {
        if (nfcAuto) return
        nfcAuto = true
        handler.removeCallbacks(nfcCycle)
        // Random start phase so two phones opened together do not stay in sync.
        handler.postDelayed(nfcCycle, nfcRandom.nextInt(700).toLong())
    }

    /** Stop scanning for good (Pair screen closed or paired). */
    fun stopNfcReader() {
        nfcWanted = false
        pauseNfcReader()
    }

    /** Stop scanning but restart it in onResume if the Pair screen still wants it. */
    private fun pauseNfcReader() {
        nfcAuto = false
        handler.removeCallbacks(nfcCycle)
        disableReader()
    }

    fun openNfcSettings() {
        try {
            startActivity(Intent(Settings.ACTION_NFC_SETTINGS))
        } catch (_: Exception) {
            startActivity(Intent(Settings.ACTION_WIRELESS_SETTINGS))
        }
    }

    private fun isOurUrl(url: String?): Boolean {
        val uri = Uri.parse(url ?: return false)
        return uri.scheme == "https" && uri.host == "127.0.0.1"
    }

    private var pinnedCertSha256: String? = null

    /** Accept only the certificate generated by our own Python server. */
    private fun isOurCertificate(error: SslError): Boolean {
        return try {
            val expected = pinnedCertSha256 ?: Python.getInstance()
                .getModule("airgap.app")
                .callAttr("get_android_cert_sha256")
                .toString()
                .lowercase()
                .also { pinnedCertSha256 = it }
            val der = SslCertificate.saveState(error.certificate)
                .getByteArray("x509-certificate") ?: return false
            val actual = MessageDigest.getInstance("SHA-256").digest(der)
                .joinToString("") { "%02x".format(it) }
            actual == expected
        } catch (e: Exception) {
            Log.e(TAG, "Certificate pin check failed", e)
            false
        }
    }

    private fun resolvePort(): Int {
        return try {
            val py = Python.getInstance()
            if (py.getModule("airgap.app").callAttr("is_android_server_ready").toBoolean()) {
                py.getModule("airgap.app").callAttr("get_android_web_port").toInt()
            } else {
                9876
            }
        } catch (_: Exception) {
            9876
        }
    }

    private fun showFatal(message: String) {
        handler.post {
            webView?.let {
                try {
                    (it.parent as? FrameLayout)?.removeView(it)
                } catch (_: Exception) { /* ignore */ }
            }
            webView = null
            val tv = TextView(this).apply {
                text = "Airgap\n\n$message"
                setTextColor(0xFFEEEEEE.toInt())
                setBackgroundColor(0xFF0C0E14.toInt())
                setPadding(48, 48, 48, 48)
                textSize = 16f
            }
            setContentView(tv)
        }
    }

    override fun onPause() {
        isActivityResumed = false
        NfcPairing.active = false
        pauseNfcReader()
        super.onPause()
        // During a call the page keeps running (in the floating window, or
        // behind another app with the call notification): no pause.
        if (!callInfoActive) webView?.onPause()
        if (isFinishing) {
            prepareForClose()
        }
    }

    override fun onStart() {
        super.onStart()
        appVisible = true
        updateProximityGuard()
        appLock?.onStart()
    }

    override fun onStop() {
        appVisible = false
        updateProximityGuard()
        appLock?.onStop()
        if (isFinishing) {
            prepareForClose()
        } else {
            maybeStartForegroundService()
        }
        super.onStop()
    }

    override fun onResume() {
        super.onResume()
        isActivityResumed = true
        if (isClosing) return
        NfcPairing.active = true
        if (nfcWanted && NfcAdapter.getDefaultAdapter(this)?.isEnabled == true) startNfcCycle()
        webView?.onResume()
        webView?.evaluateJavascript("window.airgapOnResume && window.airgapOnResume();", null)
        startPythonServer()  // no-op while the node is running
        if (webView?.url.isNullOrBlank() &&
            statusView?.visibility == android.view.View.VISIBLE &&
            isServerReady()
        ) {
            scheduleLoad(300)
        }
    }

    private fun isServerReady(): Boolean {
        return try {
            Python.getInstance()
                .getModule("airgap.app")
                .callAttr("is_android_server_ready")
                .toBoolean()
        } catch (_: Exception) {
            false
        }
    }

    private fun prepareForClose() {
        if (isClosing) return
        isClosing = true
        isTrustedPage = false
        pageLoaded = false
        handler.removeCallbacks(loadRetryRunnable)
        handler.removeCallbacksAndMessages(null)
        webView?.let { wv ->
            try {
                wv.stopLoading()
                wv.loadUrl("about:blank")
                wv.visibility = android.view.View.GONE
            } catch (_: Exception) { /* ignore */ }
        }
        statusView?.visibility = android.view.View.GONE
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        webView?.saveState(outState)
        pendingSavePath?.let { outState.putString(STATE_PENDING_SAVE, it) }
    }

    override fun onDestroy() {
        NetworkWatch.unwatch(this, networkCallback)
        networkCallback = null
        setCallAudio(false, false)
        AirgapService.setCall(this, false, false, "")  // (the call lived in this screen)
        NfcPairing.listener = null
        NfcPairing.card = null
        NfcPairing.active = false
        if (isFinishing) {
            prepareForClose()
        }
        isTrustedPage = false
        handler.removeCallbacksAndMessages(null)
        // Destroy the WebView on recreation too, or the old one (and a call in
        // it) keeps running. The node itself keeps running after the UI closes,
        // like any messenger; quit from the notification to stop it.
        webView?.let { wv ->
            try {
                wv.removeJavascriptInterface("AirgapAndroid")
                wv.stopLoading()
                (wv.parent as? FrameLayout)?.removeView(wv)
                wv.destroy()
            } catch (_: Exception) { /* ignore */ }
        }
        webView = null
        super.onDestroy()
    }

    companion object {
        private const val TAG = "Airgap"
        private const val PREFS = "airgap_prefs"
        private const val PREF_ALL_FILES_ASKED = "all_files_access_asked"
        private const val STATE_PENDING_SAVE = "pending_save_path"

        /** The open activity, so Quit can close the screen before the process ends. */
        @Volatile
        var current: java.lang.ref.WeakReference<MainActivity>? = null
    }
}
