package cn.superjlu.app;

import android.app.Activity;
import android.app.Dialog;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import androidx.webkit.Profile;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import com.chaquo.python.Python;

/** 只在独立的超星网页里输入凭据。原生层不向远程页面提供 JS 接口。 */
final class ChaoxingLogin {
    static final String LOGIN = "https://passport2.chaoxing.com/login?fid=-1&refer=https%3A%2F%2Fi.chaoxing.com";
    private static final String PROFILE = "SuperJLU-Chaoxing";
    private final Activity activity;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable onClose;
    private final boolean remember;
    private Dialog dialog;
    private WebView web;
    private CookieManager cookies;
    private Profile profile;
    private TextView status;
    private Button done, cancel;
    private boolean busy;

    ChaoxingLogin(Activity activity, boolean remember, Runnable onClose) {
        this.activity = activity;
        this.remember = remember;
        this.onClose = onClose;
    }

    static boolean allowed(Uri uri) {
        if (uri == null || !"https".equals(uri.getScheme())) return false;
        String host = uri.getHost();
        return host != null && host.equals(uri.getEncodedAuthority())
                && host.matches("([A-Za-z0-9-]+[.])*chaoxing[.]com");
    }

    boolean show() {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.MULTI_PROFILE)) return false;
        dialog = new Dialog(activity, android.R.style.Theme_Material_Light_NoActionBar);
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        LinearLayout column = new LinearLayout(activity);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setFitsSystemWindows(true);
        int pad = (int) (12 * activity.getResources().getDisplayMetrics().density);
        status = new TextView(activity);
        status.setPadding(pad, pad, pad, pad);
        status.setText("正在打开超星官方登录页…");
        column.addView(status);
        web = new WebView(activity);
        WebViewCompat.setProfile(web, PROFILE);
        profile = WebViewCompat.getProfile(web);
        cookies = profile.getCookieManager();
        cookies.setAcceptCookie(true);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                // 验证服务可在 HTTPS 子框架中加载，顶层只留在超星站点。
                if (!request.isForMainFrame()) return !"https".equals(request.getUrl().getScheme());
                if (allowed(request.getUrl())) return false;
                status.setText("已阻止离开超星站点。可取消并改用扫码。");
                return true;
            }

            @Override public void onPageStarted(WebView view, String url, Bitmap icon) {
                Uri uri = Uri.parse(url);
                if (!allowed(uri)) {
                    view.stopLoading();
                    done.setEnabled(false);
                    return;
                }
                status.setText(uri.getHost() + "\n使用手机号和密码登录，按网页提示完成验证，再点下方「完成登录」。");
            }
        });
        column.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        LinearLayout actions = new LinearLayout(activity);
        cancel = new Button(activity);
        cancel.setText("取消");
        cancel.setOnClickListener(v -> close());
        actions.addView(cancel);
        done = new Button(activity);
        done.setText("完成登录");
        done.setEnabled(false);
        done.setOnClickListener(v -> finishLogin());
        actions.addView(done, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        column.addView(actions);
        dialog.setContentView(column);
        dialog.setOnDismissListener(d -> {
            dispose();
            onClose.run();
        });
        dialog.show();
        profile.getWebStorage().deleteAllData();
        cookies.removeAllCookies(unused -> {
            if (web == null || !dialog.isShowing()) return;
            web.loadUrl(LOGIN);
            done.setEnabled(true);
        });
        return true;
    }

    private String session(String host) {
        String value = cookies.getCookie("https://" + host + ".chaoxing.com/");
        return value == null ? "" : value;
    }

    private void finishLogin() {
        if (busy || web == null || web.getUrl() == null || !allowed(Uri.parse(web.getUrl()))) return;
        busy = true;
        dialog.setCancelable(false);
        done.setEnabled(false);
        cancel.setEnabled(false);
        status.setText("正在向超星确认课程查询权限…");
        String api = session("mooc1-api"), site = session("mooc1"), catalog = session("mooc2-ans");
        String notice = session("notice");
        new Thread(() -> {
            String result;
            try {
                result = Python.getInstance().getModule("jlu_android")
                        .callAttr("finish_chaoxing_login", api, site, catalog, remember, notice).toString();
            } catch (RuntimeException error) {
                result = "retry";
            }
            String outcome = result;
            main.post(() -> {
                if (web == null || !dialog.isShowing()) return;
                if ("ready".equals(outcome)) {
                    close();
                    return;
                }
                busy = false;
                dialog.setCancelable(true);
                done.setEnabled(true);
                cancel.setEnabled(true);
                status.setText("verify".equals(outcome)
                        ? "尚未确认登录。请完成网页验证再试，或取消后改用扫码。"
                        : "暂时无法连接超星，请检查网络后重试。");
            });
        }, "chaoxing-check").start();
    }

    void close() {
        if (dialog != null && dialog.isShowing()) dialog.dismiss();
        else dispose();
    }

    private void dispose() {
        if (web == null) return;
        web.stopLoading();
        if (web.getParent() instanceof ViewGroup) ((ViewGroup) web.getParent()).removeView(web);
        web.destroy();
        web = null;
        if (cookies != null) cookies.removeAllCookies(null);
        if (profile != null) profile.getWebStorage().deleteAllData();
    }
}
