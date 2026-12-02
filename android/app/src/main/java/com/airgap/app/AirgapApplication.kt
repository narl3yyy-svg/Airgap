package com.airgap.app

import android.app.Application
import android.content.Context
import android.net.wifi.WifiManager
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform

class AirgapApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        if (TorProcess.isTorProcess(this)) return  // (only the built-in Tor runs there)
        instance = this
        UsbSerialBridge.init(this)
        // Log crashes, then let the default handler end the process as usual.
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            Log.e(TAG, "Uncaught on ${thread.name}", error)
            prev?.uncaughtException(thread, error)
        }
        loadPostQuantumLibrary()
        try {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
                Log.i(TAG, "Python runtime started")
            }
            val py = Python.getInstance()
            py.getModule("airgap.utils.platform")
                .callAttr("set_android_data_dir", filesDir.absolutePath)
        } catch (e: Exception) {
            Log.e(TAG, "Python.start failed", e)
            pythonError = e.message ?: e.javaClass.simpleName
        }
    }

    /**
     * Load libairgap_pq (constant-time ML-DSA / ML-KEM) before Python starts,
     * so pq.py's ctypes.CDLL("libairgap_pq.so") finds it already loaded. If it
     * is missing, pq.py falls back to pure Python and Settings says so.
     */
    private fun loadPostQuantumLibrary() {
        try {
            System.loadLibrary("airgap_pq")
            val extracted = java.io.File(applicationInfo.nativeLibraryDir, "libairgap_pq.so")
            if (extracted.exists()) android.system.Os.setenv("AIRGAP_PQ_LIB", extracted.path, true)
        } catch (e: Throwable) {
            Log.e(TAG, "libairgap_pq not loaded: post-quantum crypto falls back to pure Python", e)
        }
    }

    private var serverThread: Thread? = null

    /**
     * Start the Python node once per process. Called by both MainActivity and
     * AirgapService, so the node also comes back when Android restarts the
     * service without opening the app.
     */
    @Synchronized
    fun ensurePythonServer(onError: ((String) -> Unit)? = null) {
        acquireNetworkLocks()
        if (serverThread?.isAlive == true) return
        serverThread = Thread {
            try {
                val py = Python.getInstance()
                py.getModule("airgap.utils.platform")
                    .callAttr("set_android_data_dir", filesDir.absolutePath)
                py.getModule("airgap.app").callAttr("start_android_server")
            } catch (e: Exception) {
                Log.e(TAG, "Server thread failed", e)
                onError?.invoke(e.message ?: e.javaClass.simpleName)
            }
        }.apply { name = "airgap-server"; isDaemon = false; start() }
    }

    private var multicastLock: WifiManager.MulticastLock? = null

    /**
     * Android filters broadcast/multicast Wi-Fi frames unless an app holds a
     * MulticastLock, which silently breaks UDP LAN discovery on many phones.
     */
    @Synchronized
    fun acquireNetworkLocks() {
        if (multicastLock?.isHeld == true) return
        try {
            val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
            multicastLock = wifi?.createMulticastLock("airgap-discovery")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: Exception) {
            Log.w(TAG, "Multicast lock unavailable — LAN discovery may not work", e)
        }
    }

    @Synchronized
    fun releaseNetworkLocks() {
        try {
            multicastLock?.takeIf { it.isHeld }?.release()
        } catch (_: Exception) { /* ignore */ }
        multicastLock = null
    }

    companion object {
        private const val TAG = "Airgap"
        @JvmStatic
        var instance: AirgapApplication? = null

        @JvmStatic
        var pythonError: String? = null
    }
}