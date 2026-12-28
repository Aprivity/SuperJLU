package cn.superjlu.app;

import android.net.Uri;

import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.Config;
import static org.junit.Assert.*;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = {28, 35})
public class ChaoxingLoginTest {
    @Test public void loginAndRedirectStayOnOfficialHttpsHosts() {
        assertTrue(ChaoxingLogin.allowed(Uri.parse(ChaoxingLogin.LOGIN)));
        assertTrue(ChaoxingLogin.allowed(Uri.parse("https://i.chaoxing.com/")));
        for (String url : new String[]{"http://passport2.chaoxing.com/login", "javascript:alert(1)",
                "https://chaoxing.com.example.org/", "https://chaoxing.com@other.org/",
                "https://other.org@chaoxing.com/", "https://chaoxing.com:123/",
                "http://127.0.0.1:18765/", "file:///sdcard/", "intent://chaoxing.com/"}) {
            assertFalse(url, ChaoxingLogin.allowed(Uri.parse(url)));
        }
    }
}
