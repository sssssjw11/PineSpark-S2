package io.pine.dive;

import android.accessibilityservice.AccessibilityService;
import android.app.KeyguardManager;
import android.content.Context;
import android.os.Looper;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityEvent;
import org.json.JSONObject;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.*;
import org.robolectric.shadows.ShadowAccessibilityService;
import static org.robolectric.Shadows.shadowOf;
import static org.junit.Assert.*;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi",shadows={ServiceTest.Source.class})
public class ServiceTest {
    @Implements(AccessibilityService.class)
    public static class Source extends ShadowAccessibilityService {
        static AccessibilityNodeInfo root;
        static java.util.function.Supplier<AccessibilityNodeInfo> source;
        @Implementation protected AccessibilityNodeInfo getRootInActiveWindow(){return source==null?root:source.get();}
        @Resetter public static void reset(){root=null;source=null;}
    }
    static void idle(long ms){shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(ms));}
    ActivityController<Main> screen;
    ServiceController<Wayfinder> service;
    AtomicInteger calls;
    Main m;
    Wayfinder w;
    @Before public void start(){
        screen=Robolectric.buildActivity(Main.class).setup();
        m=screen.get();m.paired=true;
        service=Robolectric.buildService(Wayfinder.class).create();
        w=service.get();w.onServiceConnected();
        calls=new AtomicInteger();
        Source.root=JourneyTest.tree("休眠",calls,false);
    }
    @After public void end(){
        service.destroy();screen.close();Source.root=null;
    }
    void launch(boolean remote){
        m.edit("屏幕老是自己黑");m.previewRequest();
        assertFalse(m.remoteOffer);assertNotNull(m.boardPermit);m.boardPermit.setChecked(remote);
        m.launchRoute(m.topic,true);assertTrue(m.routing);
        assertFalse(m.remoteOffer);assertFalse(m.boardPermit.isChecked());
    }
    JSONObject poll()throws Exception{return new JSONObject(m.command(new JSONObject().put("op","poll")));}
    JSONObject tap(JSONObject shown)throws Exception{
        return new JSONObject(m.command(new JSONObject().put("op","advance")
                .put("serial",shown.getLong("serial")).put("revision",shown.getLong("revision"))));
    }
    JSONObject ready()throws Exception{
        idle(1320);
        JSONObject r=poll();assertEquals(r.toString(),"READY",r.optString("cue"));
        assertEquals("休眠",r.getString("target"));assertEquals("SLEEP",r.getString("topic"));return r;
    }
    @Test public void onlyOneClickThenUserDecides()throws Exception{
        launch(true);JSONObject seen=ready();
        assertTrue(seen.getBoolean("mayPress"));assertEquals(0,calls.get());
        assertEquals("ok",tap(seen).getString("ack"));assertEquals(1,calls.get());
        assertEquals("stale",tap(seen).getString("ack"));assertEquals(1,calls.get());
        AccessibilityNodeInfo options=JourneyTest.node("FrameLayout",null,0,1700);
        shadowOf(options).addChild(JourneyTest.node("TextView","休眠",50,120));
        shadowOf(options).addChild(JourneyTest.node("RadioButton","30 秒",360,434));
        shadowOf(options).addChild(JourneyTest.node("RadioButton","5 分钟",510,584));
        Source.root=options;
        idle(860);
        JSONObject last=poll();
        assertEquals("MANUAL",last.getString("cue"));assertFalse(last.getBoolean("mayPress"));
        assertEquals("stale",tap(last).getString("ack"));assertEquals(1,calls.get());
        m.stop("完成");assertFalse(m.acting);
    }
    @Test public void currentScreenOnly()throws Exception{
        launch(true);JSONObject seen=ready();
        Source.root=JourneyTest.node("TextView","声音和振动",28,115);
        assertEquals("stale",tap(seen).getString("ack"));assertEquals(0,calls.get());
        idle(420);assertEquals("WRONG",poll().getString("cue"));
        Source.root=JourneyTest.tree("休眠",calls,false);
        JSONObject again=ready();assertTrue(again.getLong("serial")>seen.getLong("serial"));
        assertEquals("stale",tap(seen).getString("ack"));assertEquals(0,calls.get());
        assertEquals("ok",tap(again).getString("ack"));assertEquals(1,calls.get());
        idle(3500);assertEquals("STUCK",poll().getString("cue"));assertEquals(1,calls.get());
    }
    @Test public void optInIsPerTask()throws Exception{
        launch(false);JSONObject r=ready();assertFalse(r.getBoolean("mayPress"));
        assertEquals("stale",tap(r).getString("ack"));assertEquals(0,calls.get());
        m.stop("结束");assertFalse(m.routing);assertFalse(w.has(m));
        launch(true);JSONObject fresh=ready();
        assertTrue(fresh.getBoolean("mayPress"));assertEquals("stale",tap(r).getString("ack"));
        w.onInterrupt();assertFalse(m.acting);
        assertEquals("stale",tap(fresh).getString("ack"));assertEquals(0,calls.get());
    }
    @Test public void pauseBeforeFirstFrame()throws Exception{
        launch(true);m.command(new JSONObject().put("op","pause"));
        idle(900);JSONObject paused=poll();
        assertEquals("PAUSE",paused.getString("cue"));
        assertEquals("stale",tap(paused).getString("ack"));
        m.command(new JSONObject().put("op","stop"));assertFalse(m.routing);
        assertEquals("stopped",poll().getString("phase"));assertEquals(0,calls.get());
    }
    @Test public void leaveSettingsOrLockStops()throws Exception{
        launch(true);JSONObject first=ready();
        Source.root.setPackageName("com.example.other");idle(500);
        assertFalse(m.acting);assertEquals("stale",tap(first).getString("ack"));
        Source.root=JourneyTest.tree("休眠",calls,false);launch(true);
        JSONObject second=ready();
        KeyguardManager key=(KeyguardManager)w.getSystemService(Context.KEYGUARD_SERVICE);
        shadowOf(key).setKeyguardLocked(true);
        assertEquals("stale",tap(second).getString("ack"));assertFalse(m.acting);assertEquals(0,calls.get());
    }
    @Test public void eventInvalidatesEvenAnIdenticalMenu()throws Exception{
        launch(true);JSONObject first=ready();
        w.onAccessibilityEvent(AccessibilityEvent.obtain(AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED));
        assertEquals("stale",tap(first).getString("ack"));
        JSONObject second=ready();assertFalse(first.getLong("serial")==second.getLong("serial"));
        assertEquals("stale",tap(first).getString("ack"));assertEquals(0,calls.get());
    }
}
