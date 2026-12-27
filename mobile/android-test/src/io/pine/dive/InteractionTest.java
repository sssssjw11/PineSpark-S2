package io.pine.dive;

import android.app.*;
import android.content.Intent;
import android.os.*;
import android.provider.AlarmClock;
import android.provider.CalendarContract;
import android.provider.Settings;
import android.speech.RecognizerIntent;
import android.view.*;
import android.widget.*;
import java.util.*;
import org.json.JSONObject;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.shadows.ShadowAlertDialog;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi")
public class InteractionTest {
    ActivityController<Main> c;
    Main m;
    @Before public void start(){c=Robolectric.buildActivity(Main.class).setup();m=c.get();}
    @After public void end(){c.close();}
    static View find(View v,String text){
        if(v.getVisibility()!=View.VISIBLE)return null;
        if(v instanceof TextView&&text.contentEquals(((TextView)v).getText()))return v;
        if(text.contentEquals(v.getContentDescription()==null?"":v.getContentDescription()))return v;
        if(v instanceof ViewGroup){
            ViewGroup g=(ViewGroup)v;
            for(int i=0;i<g.getChildCount();i++){
                View q=find(g.getChildAt(i),text);if(q!=null)return q;
            }
        }
        return null;
    }
    static void tap(Main m,String text){
        View v=find(m.body,text);
        assertNotNull("missing "+text,v);
        while(!v.isClickable()&&v.getParent() instanceof View)v=(View)v.getParent();
        assertTrue(v.isEnabled());assertTrue(text,v.performClick());
    }
    void tap(String text){tap(m,text);}
    JSONObject op(String action)throws Exception{
        return new JSONObject(m.command(new JSONObject().put("op",action)));
    }
    JSONObject suggestion(String draft,long rev)throws Exception{
        return new JSONObject(m.command(new JSONObject().put("op","suggest").put("draft",draft).put("revision",rev)));
    }
    void speech(String value){
        if(m.voiceRevision<0){
            m.voice();assertEquals(RecognizerIntent.ACTION_RECOGNIZE_SPEECH,shadowOf(m).getNextStartedActivity().getAction());
        }
        finishSpeech(value);
    }
    void finishSpeech(String value){
        ArrayList<String> results=new ArrayList<>();results.add(value);
        m.onActivityResult(41,Activity.RESULT_OK,new Intent().putStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS,results));
    }
    @Test public void homeRouteAndManualExit()throws Exception{
        tap("屏幕老是自己黑");
        assertEquals(Journey.Topic.SLEEP,m.topic);
        assertEquals("review",m.phase);
        tap("开始设置指路");
        AlertDialog dialog=ShadowAlertDialog.getLatestAlertDialog();
        assertNotNull(dialog);assertTrue(dialog.isShowing());
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE).performClick();
        ServiceTest.idle(100);assertFalse(m.acting);
        tap("仅打开显示设置");
        assertEquals(Settings.ACTION_DISPLAY_SETTINGS,shadowOf(m).getNextStartedActivity().getAction());
        assertEquals("handoff",m.phase);
        m.onBackPressed();assertEquals(View.VISIBLE,m.home.getVisibility());
        assertEquals("idle",m.phase);
    }
    @Test public void choosePeopleAndVoiceCorrection()throws Exception{
        tap("小票分账");assertEquals("268÷3",m.plan.value);
        assertNotNull(find(m.body,"2 人各 89.33 元，1 人 89.34 元"));
        tap("增加一人");assertEquals("268÷4",m.plan.value);
        assertNotNull(find(m.body,"每人 67.00 元"));
        tap("减少一人");assertEquals("268÷3",m.plan.value);
        speech("改成六个人");assertEquals("268÷6",m.plan.value);
        assertEquals("268元6人平摊",m.request.getText().toString());
        speech("改成四个人");assertEquals("268÷4",m.plan.value);
        tap("逐键代按");tap("用内置算板");assertEquals("running",m.phase);
        ServiceTest.idle(3650);assertEquals("done",m.phase);
        assertEquals("67.00 元",m.output.getText().toString());
        assertTrue(m.beat.getText().toString().contains("合计 268.00 元"));
        assertFalse(m.acting);
    }
    @Test public void staleAndPrivateState()throws Exception{
        long first=m.revision;
        m.request.setText("我的私有内容");
        assertEquals("stale",suggestion("1+1",first).getString("ack"));
        assertEquals("stale",suggestion("1+1",m.revision).getString("ack"));
        assertFalse(op("poll").toString().contains("我的私有内容"));
        tap("包装计时");
        c.pause();
        assertEquals("stale",suggestion("268.00元3人平摊",m.revision).getString("ack"));
        c.resume();
        assertEquals("invalid",suggestion("地图 远方",m.revision).getString("ack"));
        assertEquals("ok",suggestion("268.00元3人平摊",m.revision).getString("ack"));
        assertEquals("268÷3",m.plan.value);assertFalse(m.acting);
        assertFalse(op("poll").toString().contains("268"));
        op("stop");assertEquals("stopped",m.phase);
        assertEquals(View.GONE,m.preview.getVisibility());
    }
    @Test public void askOnlyOnceAfterConsent()throws Exception{
        m.paired=true;
        String phrase="这副无线耳机怎么才能让手机发现呢";
        speech(phrase);assertNotNull(m.finder);assertEquals("",op("poll").getString("goal"));
        tap("让松果帮我找设置");
        assertEquals("",op("poll").getString("goal"));
        ShadowAlertDialog.getLatestAlertDialog().getButton(AlertDialog.BUTTON_POSITIVE).performClick();
        ServiceTest.idle(90);assertEquals(phrase,op("poll").getString("goal"));
        JSONObject result=new JSONObject().put("op","setting").put("choice","BT").put("revision",m.revision);
        assertEquals("ok",new JSONObject(m.command(result)).getString("ack"));
        assertEquals("",op("poll").getString("goal"));assertNull(shadowOf(m).getNextStartedActivity());
        assertEquals("stale",new JSONObject(m.command(result)).getString("ack"));
        tap("查看操作步骤");assertNull(shadowOf(m).getNextStartedActivity());
        tap("确认打开");assertEquals(Settings.ACTION_BLUETOOTH_SETTINGS,shadowOf(m).getNextStartedActivity().getAction());
    }
    @Test public void menuTimeoutAndUnrecognizedResponses()throws Exception{
        m.paired=true;speech("无线耳机怎么连接");m.finder.begin();
        JSONObject result=new JSONObject().put("op","setting").put("choice","launch arbitrary app").put("revision",m.revision);
        assertEquals("stale",new JSONObject(m.command(result)).getString("ack"));
        ServiceTest.idle(15200);assertEquals("",op("poll").getString("goal"));
        assertEquals("stale",new JSONObject(m.command(result.put("choice","BT"))).getString("ack"));
        m.finder.begin();assertEquals("understand",m.phase);c.pause();c.resume();
        assertNull(m.finder);assertEquals("",op("poll").getString("goal"));
        speech("给我发验证码");assertNull(m.finder);
        speech("手机一放平，视频老是横过来，我想固定住");
        assertEquals(Journey.Topic.ROTATE,m.topic);
    }
    @Test public void headcountFollowsTheLatestRequest()throws Exception{
        speech("帮我看这张小票，三个人分");
        assertEquals("review",m.phase);assertEquals(3,m.shot.count);
        m.paired=true;m.shot.draw(m);
        JSONObject original=op("poll");assertEquals("capture",original.getString("phase"));
        assertEquals("bill",original.getString("media"));assertEquals(3,original.getInt("people"));
        assertFalse(original.toString().contains("小票"));
        speech("改成四个人");assertEquals(4,op("poll").getInt("people"));
        assertEquals("stale",suggestion("268元3人平摊",original.getLong("revision")).getString("ack"));
        assertEquals("invalid",suggestion("268元3人平摊",m.revision).getString("ack"));
        assertEquals("invalid",suggestion("计时480秒",m.revision).getString("ack"));
        assertEquals("ok",suggestion("268元4人平摊",m.revision).getString("ack"));
        assertEquals("268÷4",m.plan.value);assertFalse(m.acting);assertNull(m.shot);
        speech("看一下包装上要煮多久");assertEquals("timer",op("poll").getString("media"));
        speech("把海报上的活动放到日历");assertEquals("event",op("poll").getString("media"));
        op("stop");assertNull(m.shot);assertFalse(op("poll").has("media"));
        speech("拍小票，十三个人分");assertEquals("idle",m.phase);
    }
    @Test public void takingOverCancelsScheduledPress()throws Exception{
        m.request.setText("18+26");tap("下一步");tap("逐键代按");tap("用内置算板");
        ServiceTest.idle(610);assertEquals("1",m.expr);
        tap("5");assertEquals("hint",m.phase);assertTrue(m.guide);
        ServiceTest.idle(4500);assertEquals("1",m.expr);
        for(char k:"8+26=".toCharArray())tap(String.valueOf(k));
        assertEquals("44",m.output.getText().toString());assertFalse(m.acting);
    }
    @Test public void pauseResumeAndLeaveApplet()throws Exception{
        tap("小票分账");tap("逐键代按");tap("用内置算板");
        op("pause");ServiceTest.idle(1200);assertEquals("",m.expr);assertEquals("paused",m.phase);
        tap("继续");ServiceTest.idle(810);assertEquals("2",m.expr);
        c.pause();ServiceTest.idle(2100);assertFalse(m.acting);assertEquals("2",m.expr);
        c.resume();assertEquals("stopped",m.phase);
    }
    @Test public void changesAreReversibleBeforeHandoff(){
        speech("日程 2027-05-23 14:00 创客分享会");
        speech("提前半小时");assertEquals("2027-05-23 13:30",m.plan.value);
        tap("下一步");assertEquals("2027-05-23 13:30",m.plan.value);
        tap("改回去");assertEquals("2027-05-23 14:00",m.plan.value);
        assertEquals("创客分享会",m.plan.title);assertNull(m.undoPlan);
        speech("计时八分钟");speech("再少两分钟");assertEquals(360,m.plan.amount);
        tap("下一步");assertEquals(360,m.plan.amount);
        speech("改回去");assertEquals(480,m.plan.amount);
        speech("取消自动旋转");assertEquals(Journey.Topic.ROTATE,m.topic);
        speech("取消任务");assertEquals("stopped",m.phase);
        m.request.setText("正在修改");assertEquals("editing",m.phase);
        m.request.setText("");assertEquals("idle",m.phase);
        assertNull(shadowOf(m).getNextStartedActivity());
    }
    @Test public void systemHandoffsNeedReview(){
        tap("包装计时");
        assertNull(shadowOf(m).getNextStartedActivity());
        tap("确认并打开时钟");
        Intent timer=shadowOf(m).getNextStartedActivity();
        assertEquals(AlarmClock.ACTION_SET_TIMER,timer.getAction());
        assertEquals(480,timer.getIntExtra(AlarmClock.EXTRA_LENGTH,-1));
        assertFalse(timer.getBooleanExtra(AlarmClock.EXTRA_SKIP_UI,true));
        m.onBackPressed();tap("海报日程");tap("打开日程草稿");
        Intent event=shadowOf(m).getNextStartedActivity();assertEquals(Intent.ACTION_INSERT,event.getAction());
        assertEquals(CalendarContract.Events.CONTENT_URI,event.getData());
        assertEquals(3600000L,event.getLongExtra(CalendarContract.EXTRA_EVENT_END_TIME,-1)-
                event.getLongExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME,0));
        m.onBackPressed();tap("地图搜索");tap("确认打开");
        Intent map=shadowOf(m).getNextStartedActivity();
        assertEquals("geo",map.getData().getScheme());
        assertTrue(map.getData().getSchemeSpecificPart().contains("杭州东站"));
    }
    @Test public void oldVoiceCannotRestartAfterStopOrEditing()throws Exception{
        m.paired=true;
        m.voice();assertNotNull(shadowOf(m).getNextStartedActivity());
        c.pause();op("stop");finishSpeech("拍小票四人分");c.resume();
        assertEquals("stopped",m.phase);assertNull(m.shot);assertNull(m.plan);
        finishSpeech("计时十分钟");assertNull(m.plan);
        m.voice();assertNotNull(shadowOf(m).getNextStartedActivity());
        m.request.setText("计时六分钟");tap("下一步");
        finishSpeech("计时十分钟");assertEquals(360L,m.plan.amount);
        m.voice();assertNotNull(shadowOf(m).getNextStartedActivity());
        m.onActivityResult(41,Activity.RESULT_CANCELED,null);
        speech("再加一分钟");assertEquals(420L,m.plan.amount);
    }
    @Test public void voiceGatesAndLength(){
        Intent a=AskTile.request(m);
        m.onNewIntent(new Intent(a).putExtra("gesture","wrong"));ServiceTest.idle(20);
        assertNull(shadowOf(m).getNextStartedActivity());
        m.onNewIntent(a);ServiceTest.idle(30);
        assertEquals(RecognizerIntent.ACTION_RECOGNIZE_SPEECH,shadowOf(m).getNextStartedActivity().getAction());
        m.onNewIntent(a);ServiceTest.idle(50);assertNull(shadowOf(m).getNextStartedActivity());
        Intent b=AskTile.request(m);ServiceTest.idle(7000);m.onNewIntent(b);ServiceTest.idle(20);
        assertNull(shadowOf(m).getNextStartedActivity());
        speech(new String(new char[182]).replace('\0','字'));assertEquals(0,m.request.length());
        speech("屏幕总是黑");assertEquals(Journey.Topic.SLEEP,m.topic);
        speech("停止");assertEquals("stopped",m.phase);
    }
    @Test public void screenConsentAndEnd()throws Exception{
        m.paired=true;m.request.setText("找收藏夹");tap("看屏指路");
        assertEquals("",op("poll").getString("goal"));
        ShadowAlertDialog.getLatestAlertDialog().getButton(AlertDialog.BUTTON_POSITIVE).performClick();
        ServiceTest.idle(100);assertEquals("screen",m.phase);
        c.pause();assertEquals("找收藏夹",op("poll").getString("goal"));
        assertEquals("stale",suggestion("268元3人分",m.revision).getString("ack"));
        c.resume();tap("结束指路");assertEquals("",op("poll").getString("goal"));
        m.request.setText("请告诉我验证码");tap("看屏指路");assertNotEquals("screen",m.phase);
    }
}
