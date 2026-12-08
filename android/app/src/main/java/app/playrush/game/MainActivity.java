package app.playrush.game;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    protected void onCreate(android.os.Bundle savedInstanceState) {
        if (android.os.Build.VERSION.SDK_INT >= 28) {
            android.view.WindowManager.LayoutParams layout = getWindow().getAttributes();
            layout.layoutInDisplayCutoutMode =
                android.view.WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            getWindow().setAttributes(layout);
        }
        getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN);
        registerPlugin(RankedPrivacy.class);
        registerPlugin(PracticeStorage.class);
        super.onCreate(savedInstanceState);
        getWindow().setBackgroundDrawable(
            new android.graphics.drawable.ColorDrawable(0xff0b1018));
        android.webkit.WebView view = getBridge().getWebView();
        view.setVerticalScrollBarEnabled(false);
        view.setHorizontalScrollBarEnabled(false);
        view.setOverScrollMode(android.view.View.OVER_SCROLL_NEVER);
    }

    private android.net.ConnectivityManager connectivity;
    private boolean networkCallbackRegistered;
    private boolean legacyReceiverRegistered;
    private final android.content.BroadcastReceiver legacyNetworkChanges =
        new android.content.BroadcastReceiver() {
            @Override public void onReceive(android.content.Context context, android.content.Intent intent) {
                checkConnection();
            }
        };
    private final android.net.ConnectivityManager.NetworkCallback networkChanges =
        new android.net.ConnectivityManager.NetworkCallback() {
            @Override public void onLost(android.net.Network network) { checkConnection(); }
            @Override public void onCapabilitiesChanged(android.net.Network network,
                    android.net.NetworkCapabilities capabilities) { checkConnection(); }
        };
    private final android.os.Handler networkHandler = new android.os.Handler(android.os.Looper.getMainLooper());
    private final Runnable notifyConnection = () -> {
        if (connectivity == null || getBridge() == null) return;
        boolean online = hasInternetConnection();
        getBridge().getWebView().evaluateJavascript(
            "window.dispatchEvent(new Event('" + (online ? "pr-native-online" : "pr-native-offline") + "'))", null);
    };
    @SuppressWarnings("deprecation")
    private boolean hasInternetConnection() {
        if (android.os.Build.VERSION.SDK_INT >= 23) {
            android.net.Network network = connectivity.getActiveNetwork();
            android.net.NetworkCapabilities caps =
                network == null ? null : connectivity.getNetworkCapabilities(network);
            return caps != null && caps.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_VALIDATED);
        }
        android.net.NetworkInfo network = connectivity.getActiveNetworkInfo();
        return network != null && network.isConnected();
    }
    private void checkConnection() {
        networkHandler.removeCallbacks(notifyConnection);
        networkHandler.postDelayed(notifyConnection, 1000);
    }
    private android.app.AlertDialog returnNotice;
    private boolean rankedBackgrounded;
    private android.view.View privacyCover;

    private boolean rankedWindow() {
        return (getWindow().getAttributes().flags
            & android.view.WindowManager.LayoutParams.FLAG_SECURE) != 0;
    }

    @Override public void onPause() {
        if (rankedWindow() && privacyCover == null) {
            privacyCover = new android.view.View(this);
            privacyCover.setBackgroundColor(0xff101526);
            addContentView(privacyCover, new android.view.ViewGroup.LayoutParams(-1, -1));
        }
        super.onPause();
    }

    @Override public void onResume() {
        super.onResume();
        if (privacyCover != null) {
            ((android.view.ViewGroup) privacyCover.getParent()).removeView(privacyCover);
            privacyCover = null;
        }
        if (rankedBackgrounded && rankedWindow() && (returnNotice == null || !returnNotice.isShowing())) {
            android.app.AlertDialog notice = new android.app.AlertDialog.Builder(this)
                .setTitle("العودة إلى المباراة")
                .setMessage("غادرت شاشة المباراة. استمر توقيت الجولة أثناء غيابك.")
                .setPositiveButton("متابعة اللعب", null)
                .create();
            notice.getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_SECURE);
            returnNotice = notice;
            notice.setOnDismissListener(dialog -> returnNotice = null);
            notice.show();
        }
        rankedBackgrounded = false;
        if (getBridge() != null) getBridge().getWebView().evaluateJavascript(
            "window.dispatchEvent(new Event('pr-native-resume'))", null);
    }
    @SuppressWarnings("deprecation")
    @Override public void onStart() {
        super.onStart();
        connectivity = (android.net.ConnectivityManager) getSystemService(android.content.Context.CONNECTIVITY_SERVICE);
        if (connectivity == null) return;
        if (android.os.Build.VERSION.SDK_INT >= 24) {
            connectivity.registerDefaultNetworkCallback(networkChanges);
            networkCallbackRegistered = true;
        } else {
            registerReceiver(legacyNetworkChanges, new android.content.IntentFilter(
                android.net.ConnectivityManager.CONNECTIVITY_ACTION));
            legacyReceiverRegistered = true;
        }
        checkConnection();
    }
    @Override public void onStop() {
        rankedBackgrounded = rankedWindow();
        if (networkCallbackRegistered) {
            connectivity.unregisterNetworkCallback(networkChanges);
            networkCallbackRegistered = false;
        }
        if (legacyReceiverRegistered) {
            unregisterReceiver(legacyNetworkChanges);
            legacyReceiverRegistered = false;
        }
        networkHandler.removeCallbacks(notifyConnection);
        connectivity = null;
        super.onStop();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (getBridge() != null) {
            getBridge().getWebView().evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('pr-native-focus',{detail:" + hasFocus + "}))", null);
        }
        if (hasFocus) {
            androidx.core.view.WindowInsetsControllerCompat controller =
                androidx.core.view.WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
            controller.setSystemBarsBehavior(
                androidx.core.view.WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            controller.hide(androidx.core.view.WindowInsetsCompat.Type.systemBars());
        }
    }
}
