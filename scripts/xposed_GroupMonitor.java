package com.example.wxmon;

import android.util.Log;

import org.json.JSONObject;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;
import de.robv.android.xposed.callbacks.XC_LoadPackage;

/**
 * 微信群成员变动监控 —— LSPosed / Xposed 版骨架（不需要 PC 微信）。
 *
 * 原理
 * ────
 * 微信把群里的 "xxx退出了群聊" 这类系统消息存进消息库（MsgInfo）。
 * 勾住「消息入库」方法，判断类型是 10000/10002 且 talker 是群，就把内容
 * 丢给同一个解析规则，命中退群/被踢就 HTTP 上报。
 *
 * 版本适配（必读）
 * ────────────────
 * 微信混淆类名每个版本都在变，所以本文件不写死类名，而是：
 *   1) 先试已知候选类名（CANDIDATE_STORAGE_CLASSES）；
 *   2) 都找不到时，遍历已加载的类，按「方法参数只包含一个 MsgInfo 类型」
 *      的特征自动定位 MsgInfoStorage。
 * 用 jadx 打开你手上那个版本的 apk，搜 "退出了群聊" 或 10000，
 * 顺着引用找到入库方法，把类名补进候选列表最省事。
 *
 * 编译
 * ────
 *   Android Studio 新建 "No Activity" 项目 + Xposed API 依赖：
 *     compileOnly 'de.robv.android.xposed:api:82'
 *   把本文件放进 src/main/java，AndroidManifest 里声明 xposed_init，
 *   assets/xposed_init 写 com.example.wxmon.GroupMonitorHook。
 *   meta-data 声明 xposedmodule / xposeddescription / xposedminversion。
 *
 * 注意：非官方注入，用小号与独立设备验证。目标应用更新后通常需要重新适配类名。
 */
public class GroupMonitorHook implements IXposedHookLoadPackage {

    private static final String TAG = "wxmon";

    /** 上报地址：改成你的服务（也可以用本项目的 webhook 通道） */
    private static final String WEBHOOK = "http://192.168.1.10:8080/wxmon/hook";

    /** 想只看某些群时填群 id（xxx@chatroom），空表示全部群 */
    private static final Set<String> ROOM_WHITELIST = new HashSet<>();

    /** 去抖窗口（毫秒） */
    private static final long DEDUP_MS = 120_000;

    /** 群里系统消息的类型 */
    private static final int[] SYS_TYPES = {10000, 10002};

    /** 已知的 MsgInfoStorage 候选类名，按版本补充 */
    private static final String[] CANDIDATE_STORAGE_CLASSES = {
            "com.tencent.mm.storage.MsgInfoStorage",
            "com.tencent.mm.storage.y2",
            "com.tencent.mm.storage.z2",
            "com.tencent.mm.storage.a4",
    };

    /** 消息实体类候选名（含 field_talker / field_content / field_type） */
    private static final String[] CANDIDATE_MSGINFO_CLASSES = {
            "com.tencent.mm.storage.MsgInfo",
            "com.tencent.mm.storage.bu",
            "com.tencent.mm.storage.bv",
            "com.tencent.mm.storage.bt",
    };

    private static final Map<String, Long> DEDUP = new HashMap<>();

    // 与 Python 版完全一致的解析规则
    private static final Pattern P_KICK_SELF =
            Pattern.compile("^你将\\s*[\"“]?([^\"”]+?)[\"”]?\\s*移出了群聊");
    private static final Pattern P_KICK_BY =
            Pattern.compile("^[\"“]?([^\"”]+?)[\"”]?\\s*将\\s*[\"“]?([^\"”]+?)[\"”]?\\s*移出了群聊");
    private static final Pattern P_KICKED_ME =
            Pattern.compile("^你被\\s*[\"“]?([^\"”]+?)[\"”]?\\s*移出了群聊");
    private static final Pattern P_LEAVE =
            Pattern.compile("^[\"“]?([^\"”]+?)[\"”]?\\s*退出了群聊");
    private static final Pattern P_JOIN_INVITE =
            Pattern.compile("^[\"“]?([^\"”]+?)[\"”]?\\s*邀请\\s*[\"“]?([^\"”]+?)[\"”]?\\s*加入了群聊");
    private static final Pattern P_JOIN_SCAN =
            Pattern.compile("^[\"“]?([^\"”]+?)[\"”]?\\s*通过.+?加入群聊");

    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
        if (!"com.tencent.mm".equals(lpparam.packageName)) return;

        hookStorage(lpparam.classLoader);
    }

    private void hookStorage(ClassLoader cl) {
        Class<?> storage = null;
        for (String cn : CANDIDATE_STORAGE_CLASSES) {
            storage = XposedHelpers.findClassIfExists(cn, cl);
            if (storage != null) break;
        }
        if (storage == null) {
            storage = discoverStorageByMsgInfoArg(cl);
        }
        if (storage == null) {
            XposedBridge.log(TAG + ": 没定位到 MsgInfoStorage，请用 jadx 找当前版本类名");
            return;
        }
        XposedBridge.log(TAG + ": 命中 " + storage.getName());

        Class<?> msgInfo = findMsgInfoClass(cl);
        if (msgInfo == null) {
            XposedBridge.log(TAG + ": 没定位到 MsgInfo 实体类");
            return;
        }

        int hooked = 0;
        for (java.lang.reflect.Method m : storage.getDeclaredMethods()) {
            Class<?>[] ps = m.getParameterTypes();
            if (ps.length != 1 || !ps[0].getName().equals(msgInfo.getName())) continue;
            try {
                XposedBridge.hookMethod(m, new MsgHook(msgInfo));
                hooked++;
            } catch (Throwable t) {
                XposedBridge.log(TAG + ": hook " + m.getName() + " 失败 " + t);
            }
        }
        XposedBridge.log(TAG + ": 已 hook " + hooked + " 个入库方法");
    }

    /** 兜底：找一个参数类型名字像 MsgInfo 的类 */
    private Class<?> discoverStorageByMsgInfoArg(ClassLoader cl) {
        String msgClassName = findMsgInfoClass(cl) == null ? null : findMsgInfoClass(cl).getName();
        if (msgClassName == null) return null;
        for (Class<?> c : LoadedClasses.snapshot()) {
            if (c.getClassLoader() != cl) continue;
            for (java.lang.reflect.Method m : c.getDeclaredMethods()) {
                Class<?>[] ps = m.getParameterTypes();
                if (ps.length == 1 && ps[0].getName().equals(msgClassName)) {
                    return c;
                }
            }
        }
        return null;
    }

    private Class<?> findMsgInfoClass(ClassLoader cl) {
        for (String cn : CANDIDATE_MSGINFO_CLASSES) {
            Class<?> c = XposedHelpers.findClassIfExists(cn, cl);
            if (c != null) return c;
        }
        return null;
    }

    /** 消息入库 hook */
    private class MsgHook extends XC_MethodHook {
        private final Class<?> msgInfo;

        MsgHook(Class<?> msgInfo) {
            this.msgInfo = msgInfo;
        }

        @Override
        protected void afterHookedMethod(MethodHookParam param) {
            try {
                Object msg = param.args[0];
                if (msg == null || !msgInfo.isInstance(msg)) return;

                int type = getIntField(msg, "field_type", "type");
                if (!isSysType(type)) return;

                String talker = getStrField(msg, "field_talker", "talker");
                String content = getStrField(msg, "field_content", "content");
                if (talker == null || content == null) return;
                if (!talker.endsWith("@chatroom")) return;
                if (!ROOM_WHITELIST.isEmpty() && !ROOM_WHITELIST.contains(talker)) return;

                handleSystemMessage(talker, content);
            } catch (Throwable t) {
                XposedBridge.log(TAG + ": 处理消息异常 " + t);
            }
        }
    }

    // ---------------- 解析与上报 ----------------

    private void handleSystemMessage(String roomId, String raw) {
        String content = normalize(raw);
        String action = null, name = null, operator = null;

        Matcher m;
        if (content.equals("你退出了群聊")) {
            report(roomId, "self_leave", "本账号", null, content);
            return;
        } else if ((m = P_KICK_SELF.matcher(content)).find()) {
            action = "kick"; name = m.group(1); operator = "你";
        } else if ((m = P_KICKED_ME.matcher(content)).find()) {
            action = "kick"; name = "你"; operator = m.group(1);
        } else if ((m = P_KICK_BY.matcher(content)).find()) {
            action = "kick"; operator = m.group(1); name = m.group(2);
        } else if ((m = P_LEAVE.matcher(content)).find()) {
            action = "leave"; name = m.group(1);
        } else if ((m = P_JOIN_INVITE.matcher(content)).find()) {
            action = "join"; operator = m.group(1); name = m.group(2);
        } else if ((m = P_JOIN_SCAN.matcher(content)).find()) {
            action = "join"; name = m.group(1);
        }

        if (action == null || name == null || name.isEmpty()) return;
        report(roomId, action, name, operator, content);
    }

    private void report(String roomId, String action, String name, String operator, String raw) {
        String key = roomId + "|" + action + "|" + name;
        long now = System.currentTimeMillis();
        Long last = DEDUP.get(key);
        if (last != null && now - last < DEDUP_MS) return;
        DEDUP.put(key, now);
        if (DEDUP.size() > 2000) DEDUP.clear();

        JSONObject ev = new JSONObject();
        try {
            ev.put("ts", now);
            ev.put("room_id", roomId);
            ev.put("action", action);
            ev.put("name", name);
            if (operator != null) ev.put("operator", operator);
            ev.put("raw", raw);
            ev.put("source", "xposed");
            ev.put("wxid", JSONObject.NULL);
        } catch (Exception ignored) {
        }
        final String body = ev.toString();
        Log.i(TAG, body);
        new Thread(() -> post("{\"text\":" + quote(textOf(action, name, operator, roomId)) + ",\"event\":" + body + "}")).start();
    }

    private String textOf(String action, String name, String operator, String roomId) {
        String icon = "leave".equals(action) ? "🚪" : "kick".equals(action) ? "👢" : "✅";
        String label = "leave".equals(action) ? "主动退群"
                : "kick".equals(action) ? "被移出群聊"
                : "join".equals(action) ? "加入群聊" : action;
        StringBuilder sb = new StringBuilder();
        sb.append(icon).append(" 【").append(label).append("】\n");
        sb.append("群聊：").append(roomId).append('\n');
        sb.append("成员：").append(name).append('\n');
        if (operator != null) sb.append("操作人：").append(operator).append('\n');
        return sb.toString();
    }

    private void post(String json) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(WEBHOOK).openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(8000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            try (OutputStream os = conn.getOutputStream()) {
                os.write(json.getBytes(StandardCharsets.UTF_8));
            }
            int code = conn.getResponseCode();
            if (code / 100 != 2) XposedBridge.log(TAG + ": webhook " + code);
        } catch (Throwable t) {
            XposedBridge.log(TAG + ": 上报失败 " + t);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    // ---------------- 工具 ----------------

    private static String normalize(String s) {
        if (s == null) return "";
        return s.replace('\u2005', ' ')
                .replace("\u200b", "")
                .replace("\u200c", "")
                .replace("\u200d", "")
                .replace("\ufeff", "")
                .replace('\u3000', ' ')
                .trim()
                .replaceAll("\\s+", " ");
    }

    private static boolean isSysType(int t) {
        for (int v : SYS_TYPES) if (v == t) return true;
        return false;
    }

    private static int getIntField(Object o, String... names) {
        for (String n : names) {
            try {
                Object v = XposedHelpers.getObjectField(o, n);
                if (v instanceof Integer) return (Integer) v;
            } catch (Throwable ignored) {
            }
        }
        return -1;
    }

    private static String getStrField(Object o, String... names) {
        for (String n : names) {
            try {
                Object v = XposedHelpers.getObjectField(o, n);
                if (v instanceof String) return (String) v;
            } catch (Throwable ignored) {
            }
        }
        return null;
    }

    private static String quote(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default: sb.append(c);
            }
        }
        return sb.append('"').toString();
    }

    /** 已加载类快照：给兜底探测用，按需替换成 ClassLoader 扫描实现 */
    private static final class LoadedClasses {
        private static final List<Class<?>> LIST = new ArrayList<>();

        static void add(Class<?> c) {
            if (c != null) LIST.add(c);
        }

        static List<Class<?>> snapshot() {
            return LIST;
        }
    }
}
