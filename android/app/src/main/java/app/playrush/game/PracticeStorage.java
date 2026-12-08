package app.playrush.game;

import android.content.Context;
import android.content.SharedPreferences;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.regex.Pattern;

@CapacitorPlugin(name = "PracticeStorage")
public class PracticeStorage extends Plugin {
    private static final Pattern KEY = Pattern.compile(
        "pr\\.match\\.local\\.2\\.(huroof|career|whoami|knowledge)\\.(beginner|medium|hard|expert)"
    );
    private static final int MAX_LENGTH = 32768;

    private String key(PluginCall call) {
        String value = call.getString("key");
        if (value == null || !KEY.matcher(value).matches()) {
            call.reject("Invalid practice slot");
            return null;
        }
        return value;
    }

    private SharedPreferences checkpoints() {
        return getContext().getSharedPreferences("playrush_practice_slots", Context.MODE_PRIVATE);
    }

    @PluginMethod
    public void loadSlot(PluginCall call) {
        String key = key(call);
        if (key == null) return;
        SharedPreferences prefs = checkpoints();
        JSObject result = new JSObject();
        result.put("exists", prefs.contains(key));
        result.put("value", prefs.getString(key, ""));
        call.resolve(result);
    }

    @PluginMethod
    public void saveSlot(PluginCall call) {
        String key = key(call);
        if (key == null) return;
        String value = call.getString("value");
        if (value == null || value.length() > MAX_LENGTH) {
            call.reject("Invalid practice checkpoint");
            return;
        }
        // Capacitor dispatches calls on its plugin thread. Acknowledge only after
        // the disk write completes, including a tombstone for discarded slots.
        if (checkpoints().edit().putString(key, value).commit()) call.resolve();
        else call.reject("Could not persist practice checkpoint");
    }
}
