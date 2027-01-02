package com.hearthledger.launcher

import android.annotation.SuppressLint
import android.app.AlertDialog
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.webkit.CookieManager
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private companion object {
        const val PREFS = "hl_router_prefs"
        const val KEY_LAN = "lan_url"
        const val KEY_ZT = "zt_url"
        const val DEFAULT_LAN = "http://192.0.2.10:3005"
        const val DEFAULT_ZT = "http://198.51.100.10:3005"
        const val TIMEOUT_MS = 2000

        private val ANDROID_TOPBAR_FIX_JS = """
            (function () {
              if (document.getElementById('hl-android-fixes')) return;
              var st = document.createElement('style');
              st.id = 'hl-android-fixes';
              st.textContent = [
                '@media (max-width: 820px) {',
                '  .topbar { display: flex !important; flex-wrap: wrap !important; align-items: center !important; gap: 8px !important; padding: 8px 12px !important; }',
                '  .topbar .brand-row.compact { order: 1; margin-right: auto; min-width: 0; }',
                '  .topbar .brand-name { font-size: 1rem; white-space: nowrap; }',
                '  .topbar-actions { display: contents !important; }',
                '  .xp-pill { order: 2; white-space: nowrap; }',
                '  #user-pill { order: 3; max-width: 110px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.78rem; padding: 3px 8px; }',
                '  #btn-logout { order: 4; white-space: nowrap; }',
                '  .topbar::after { content: ""; order: 5; flex-basis: 100%; height: 0; }',
                '  .month-nav, #month-picker { order: 6; margin-right: auto; max-width: calc(100% - 76px); }',
                '  .month-nav-label { min-width: 72px; padding: 0 6px; font-size: 0.82rem; }',
                '  .month-nav-btn { width: 32px; height: 32px; }',
                '  .month-nav-today { font-size: 0.72rem; padding: 0 7px; }',
                '  #btn-sync-top { order: 7; white-space: nowrap; }',
                '  .month-popover { left: 0 !important; right: auto !important; max-width: calc(100vw - 24px) !important; }',
                '  .tab-nav { -webkit-overflow-scrolling: touch; gap: 4px; padding: 4px; }',
                '  .tab-btn { padding: 8px 11px; font-size: 0.84rem; }',
                '}'
              ].join('\n');
              (document.head || document.documentElement).appendChild(st);
            })();
        """.trimIndent()
    }

    private lateinit var webView: WebView
    private lateinit var statusOverlay: LinearLayout
    private lateinit var statusText: TextView
    private lateinit var retryBtn: Button
    private lateinit var editUrlsBtn: Button
    private lateinit var spinner: ProgressBar

    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private val executor = Executors.newFixedThreadPool(3)

    private val filePicker = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val uris = WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data)
        fileCallback?.onReceiveValue(uris)
        fileCallback = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Stay clear of status bar, camera cutout (e.g. S24 Ultra), navigation bar & keyboard
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val isDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        val surfaceBg = if (isDark) Color.parseColor("#07100E") else Color.parseColor("#F2F4F3")
        val statusBg = Color.parseColor("#0E7C66")
        window.statusBarColor = statusBg
        window.navigationBarColor = surfaceBg
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = !isDark
        }

        val statusBarSpacer = View(this).apply {
            setBackgroundColor(statusBg)
        }
        val contentFrame = FrameLayout(this).apply {
            setBackgroundColor(surfaceBg)
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(surfaceBg)
        }

        webView = WebView(this).apply {
            visibility = View.GONE
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.allowFileAccess = false
            CookieManager.getInstance().setAcceptCookie(true)
            CookieManager.getInstance().setAcceptThirdPartyCookies(this, true)
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    view?.evaluateJavascript(ANDROID_TOPBAR_FIX_JS, null)
                    statusOverlay.visibility = View.GONE
                    webView.visibility = View.VISIBLE
                }

                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?
                ) {
                    if (request?.isForMainFrame == true) {
                        probeAndLoad()
                    }
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    view: WebView?,
                    callback: ValueCallback<Array<Uri>>?,
                    params: FileChooserParams?
                ): Boolean {
                    fileCallback?.onReceiveValue(null)
                    fileCallback = callback
                    val intent = params?.createIntent() ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                        type = "*/*"
                        addCategory(Intent.CATEGORY_OPENABLE)
                    }
                    filePicker.launch(intent)
                    return true
                }
            }
        }

        spinner = ProgressBar(this)
        statusText = TextView(this).apply {
            text = "Checking Home LAN and ZeroTier…"
            textSize = 15f
            setTextColor(if (isDark) Color.parseColor("#ECF3F0") else Color.parseColor("#0C1A18"))
            gravity = Gravity.CENTER
            setPadding(0, 28, 0, 20)
        }
        val titleText = TextView(this).apply {
            text = "HomeLedger"
            textSize = 22f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(if (isDark) Color.parseColor("#2DD4A8") else Color.parseColor("#0E7C66"))
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, 12)
        }
        retryBtn = Button(this).apply {
            text = "Retry"
            setBackgroundColor(Color.parseColor("#0E7C66"))
            setTextColor(Color.parseColor("#FAFBFA"))
            visibility = View.GONE
            setOnClickListener { probeAndLoad() }
        }
        editUrlsBtn = Button(this).apply {
            text = "Edit URLs"
            visibility = View.GONE
            setOnClickListener { showEditDialog() }
        }

        statusOverlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(64, 64, 64, 64)
            addView(titleText)
            addView(spinner)
            addView(statusText)
            addView(retryBtn)
            addView(editUrlsBtn)
        }

        contentFrame.addView(webView, FrameLayout.LayoutParams(-1, -1))
        contentFrame.addView(statusOverlay, FrameLayout.LayoutParams(-1, -1))
        root.addView(statusBarSpacer, LinearLayout.LayoutParams(-1, 0))
        root.addView(contentFrame, LinearLayout.LayoutParams(-1, 0, 1f))
        setContentView(root)

        ViewCompat.setOnApplyWindowInsetsListener(root) { _, windowInsets ->
            val bars = windowInsets.getInsets(
                WindowInsetsCompat.Type.systemBars() or
                    WindowInsetsCompat.Type.displayCutout()
            )
            val ime = windowInsets.getInsets(WindowInsetsCompat.Type.ime())
            val topInset = bars.top
            val bottomInset = maxOf(bars.bottom, ime.bottom)

            statusBarSpacer.layoutParams = statusBarSpacer.layoutParams.apply {
                height = topInset
            }
            contentFrame.setPadding(bars.left, 0, bars.right, bottomInset)
            WindowInsetsCompat.CONSUMED
        }
        ViewCompat.requestApplyInsets(root)

        probeAndLoad()
    }

    private fun getUrls(): Pair<String, String> {
        val prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        val lan = (prefs.getString(KEY_LAN, DEFAULT_LAN) ?: DEFAULT_LAN).trimEnd('/')
        val zt = (prefs.getString(KEY_ZT, DEFAULT_ZT) ?: DEFAULT_ZT).trimEnd('/')
        return lan to zt
    }

    private fun probe(baseUrl: String): Boolean {
        return try {
            val conn = (URL("$baseUrl/api/health").openConnection() as HttpURLConnection).apply {
                connectTimeout = TIMEOUT_MS
                readTimeout = TIMEOUT_MS
                requestMethod = "GET"
            }
            val code = conn.responseCode
            conn.disconnect()
            code in 200..299
        } catch (_: Exception) {
            false
        }
    }

    private fun probeAndLoad() {
        val (lan, zt) = getUrls()
        webView.visibility = View.GONE
        statusOverlay.visibility = View.VISIBLE
        spinner.visibility = View.VISIBLE
        retryBtn.visibility = View.GONE
        editUrlsBtn.visibility = View.GONE
        statusText.text = "Checking Home LAN and ZeroTier…"

        executor.execute {
            val lanFuture = executor.submit<Boolean> { probe(lan) }
            val ztFuture = executor.submit<Boolean> { probe(zt) }
            val lanOk = runCatching { lanFuture.get() }.getOrDefault(false)
            val chosen = if (lanOk) {
                lan
            } else {
                val ztOk = runCatching { ztFuture.get() }.getOrDefault(false)
                if (ztOk) zt else null
            }

            runOnUiThread {
                if (chosen != null) {
                    statusText.text = "Connecting to $chosen…"
                    webView.loadUrl(chosen)
                } else {
                    spinner.visibility = View.GONE
                    statusText.text =
                        "Neither host responded:\n• $lan\n• $zt\n\nCheck Wi-Fi or ZeroTier and retry."
                    retryBtn.visibility = View.VISIBLE
                    editUrlsBtn.visibility = View.VISIBLE
                }
            }
        }
    }

    private fun showEditDialog() {
        val (lan, zt) = getUrls()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 24, 48, 0)
        }
        val lanInput = EditText(this).apply {
            setText(lan)
            hint = "Home LAN URL"
        }
        val ztInput = EditText(this).apply {
            setText(zt)
            hint = "ZeroTier VPN URL"
        }
        box.addView(TextView(this).apply { text = "Home Network URL" })
        box.addView(lanInput)
        box.addView(TextView(this).apply { text = "ZeroTier VPN URL"; setPadding(0, 20, 0, 0) })
        box.addView(ztInput)

        AlertDialog.Builder(this)
            .setTitle("Server URLs")
            .setView(box)
            .setPositiveButton("Save & Retry") { _, _ ->
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putString(KEY_LAN, lanInput.text.toString().trim().trimEnd('/'))
                    .putString(KEY_ZT, ztInput.text.toString().trim().trimEnd('/'))
                    .apply()
                probeAndLoad()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (webView.visibility == View.VISIBLE && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }
}
