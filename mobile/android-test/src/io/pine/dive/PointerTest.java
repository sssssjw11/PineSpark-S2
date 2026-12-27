package io.pine.dive;

import android.app.KeyguardManager;
import android.content.Context;
import android.graphics.*;
import android.os.Build;
import android.view.*;
import java.io.*;
import java.util.*;
import org.json.JSONObject;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.shadow.api.Shadow;
import org.robolectric.shadows.*;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class PointerTest {
    ActivityController<Main> screen;
    Main m;
    @Before public void setUp(){
        screen=Robolectric.buildActivity(Main.class).setup();
        m=screen.get();m.paired=true;
        ShadowSettings.setCanDrawOverlays(true);
    }
    @After public void after(){screen.close();ShadowSettings.setCanDrawOverlays(false);}
    List<View> overlays(){
        ShadowWindowManagerImpl wm=Shadow.extract(m.getWindowManager());
        ArrayList<View> out=new ArrayList<>();
        for(View v:wm.getViews())if((v instanceof Pointer.Anchor||v instanceof Pointer.Ring)&&v.getVisibility()==View.VISIBLE)out.add(v);
        return out;
    }
    JSONObject request(JSONObject msg)throws Exception{return new JSONObject(m.command(msg));}
    JSONObject poll()throws Exception{return request(new JSONObject().put("op","poll"));}
    JSONObject marker()throws Exception{
        return new JSONObject().put("op","mark").put("x",530).put("y",470).put("seq",8).put("revision",m.revision);
    }
    JSONObject hint()throws Exception{
        return new JSONObject().put("op","step").put("cue","point").put("seq",8).put("n",1)
                .put("label","小票分账").put("revision",m.revision);
    }
    static void drawWindows(Canvas c,List<View> views){
        for(View v:views){
            int[] at=new int[2];v.getLocationOnScreen(at);
            WindowManager.LayoutParams lp=(WindowManager.LayoutParams)v.getLayoutParams();
            assertTrue((lp.flags&WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)!=0);
            assertTrue((lp.flags&WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE)!=0);
            assertTrue(lp.alpha<=.8f);
            c.save();c.translate(at[0],at[1]);c.saveLayerAlpha(0,0,v.getWidth(),v.getHeight(),(int)(lp.alpha*255));
            v.draw(c);c.restore();c.restore();
        }
    }
    static void save(Bitmap b,String file)throws Exception{
        File dir=new File(System.getProperty("pine.evidence"));
        dir.mkdirs();
        try(FileOutputStream out=new FileOutputStream(new File(dir,file+"-"+Build.VERSION.SDK_INT+".png"))){
            b.compress(Bitmap.CompressFormat.PNG,100,out);
        }
    }
    void launch(){
        Optics.begin(m,"找小票分账",true);
        screen.pause();ServiceTest.idle(770);
    }
    @Test public void opticalRoundTripAndRender()throws Exception{
        Bitmap underlying=Bitmap.createBitmap(786,1704,Bitmap.Config.ARGB_8888);
        m.getWindow().getDecorView().draw(new Canvas(underlying));
        launch();
        JSONObject state=poll();
        assertTrue(state.toString(),state.has("frame"));assertEquals(4,overlays().size());
        File dir=new File(System.getProperty("pine.evidence"));dir.mkdirs();
        try(FileOutputStream out=new FileOutputStream(new File(dir,"geometry-"+Build.VERSION.SDK_INT+".json"))){
            out.write(state.getJSONObject("frame").toString().getBytes("UTF-8"));
        }
        Bitmap fixture=underlying.copy(Bitmap.Config.ARGB_8888,true);
        drawWindows(new Canvas(fixture),overlays());save(fixture,"anchors");
        assertEquals("stale",request(marker()).getString("ack"));
        assertEquals("ok",request(hint()).getString("ack"));
        assertEquals("stale",request(marker().put("x",0)).getString("ack"));
        assertEquals("stale",request(marker().put("revision",m.revision-1)).getString("ack"));
        assertEquals("ok",request(marker().put("x",187).put("y",609)).getString("ack"));
        ServiceTest.idle(500);
        assertEquals(1,overlays().size());assertTrue(overlays().get(0) instanceof Pointer.Ring);
        drawWindows(new Canvas(underlying),overlays());save(underlying,"ring");
        ServiceTest.idle(Pointer.FLASH_MS+40);assertEquals(4,overlays().size());
        assertEquals("stale",request(marker()).getString("ack"));
        screen.resume();ServiceTest.idle(200);assertTrue(overlays().isEmpty());assertFalse(poll().has("frame"));
        assertTrue(m.beat.getText().toString().contains("小票分账"));
    }
    @Test public void coachingIsExplicitLocalAndNonInteractive()throws Exception{
        m.request.setText("之前输入的内容");
        m.board.setText("● 松果在线");Home.refresh(m);
        InteractionTest.tap(m,"面对面指路  ·  点松果，手机亮圈");
        assertFalse(poll().has("localOnly"));
        ShadowAlertDialog.getLatestAlertDialog().getButton(android.app.AlertDialog.BUTTON_POSITIVE).performClick();
        ServiceTest.idle(600);
        assertTrue(poll().getBoolean("localOnly"));
        assertEquals("",poll().getString("goal"));assertEquals("",m.request.getText().toString());
        assertFalse(poll().has("frame"));assertFalse(m.acting);
        SmokeTest.picture(m,"coach");
        JSONObject manual=hint().put("cue","manual").put("label","");
        assertEquals("stale",request(manual).getString("ack"));
        screen.pause();ServiceTest.idle(750);
        assertTrue(poll().has("frame"));assertEquals(4,overlays().size());
        assertEquals("stale",request(hint()).getString("ack"));
        assertEquals("stale",request(hint().put("cue","manual")).getString("ack"));
        assertEquals("stale",request(marker()).getString("ack"));
        manual.put("revision",m.revision);
        assertEquals("ok",request(manual).getString("ack"));
        assertEquals("stale",request(manual).getString("ack"));
        assertEquals("ok",request(marker()).getString("ack"));
        ServiceTest.idle(120);assertEquals(1,overlays().size());
        View ring=overlays().get(0);assertTrue(ring instanceof Pointer.Ring);
        WindowManager.LayoutParams w=(WindowManager.LayoutParams)ring.getLayoutParams();
        assertTrue((w.flags&WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)!=0);
        assertFalse(m.acting);
        request(new JSONObject().put("op","stop"));
        assertNull(m.optics);assertTrue(overlays().isEmpty());assertFalse(poll().has("localOnly"));
        screen.resume();
    }
    @Test public void coachingDialogCannotResurrectAStoppedTask()throws Exception{
        m.request.setText("面对面指路");m.previewRequest();
        android.app.AlertDialog d=ShadowAlertDialog.getLatestAlertDialog();
        m.stop("模拟用户按下 Fn");d.getButton(android.app.AlertDialog.BUTTON_POSITIVE).performClick();
        ServiceTest.idle(500);assertNull(m.optics);assertFalse(poll().has("localOnly"));
        ShadowSettings.setCanDrawOverlays(false);
        Optics.localOffer(m);
        assertEquals("前往设置",ShadowAlertDialog.getLatestAlertDialog().getButton(android.app.AlertDialog.BUTTON_POSITIVE).getText().toString());
        assertTrue(overlays().isEmpty());assertFalse(poll().has("frame"));
    }
    @Test public void revokeAfterManualHint()throws Exception{
        launch();assertTrue(poll().has("frame"));
        assertEquals("ok",request(hint().put("cue","manual").put("label","")).getString("ack"));
        screen.resume();ServiceTest.idle(200);
        assertEquals("stale",request(marker()).getString("ack"));
        screen.pause();ServiceTest.idle(800);
        assertEquals("stale",request(marker()).getString("ack"));
        screen.resume();
    }
    @Test public void revokedOrLocked()throws Exception{
        launch();assertTrue(poll().has("frame"));
        assertEquals("ok",request(hint()).getString("ack"));
        KeyguardManager guard=m.getSystemService(KeyguardManager.class);
        shadowOf(guard).setKeyguardLocked(true);
        assertEquals("stale",request(marker()).getString("ack"));assertFalse(poll().has("frame"));
        assertTrue(overlays().isEmpty());m.stop("结束");screen.resume();
        ShadowSettings.setCanDrawOverlays(false);launch();assertFalse(poll().has("frame"));
        assertTrue(overlays().isEmpty());screen.resume();
    }
    @Test public void cancelInvalidatesPendingDrawAndLateStep()throws Exception{
        Optics.begin(m,"找小票分账",true);JSONObject old=hint();
        screen.pause();m.stop("提前结束");ServiceTest.idle(800);
        assertTrue(overlays().isEmpty());assertEquals("stale",request(old).getString("ack"));
        screen.resume();launch();
        assertEquals("stale",request(hint().put("label","付款")).getString("ack"));
        assertEquals("ok",request(hint()).getString("ack"));assertTrue(poll().has("frame"));
        assertEquals("ok",request(marker()).getString("ack"));
        request(new JSONObject().put("op","stop"));ServiceTest.idle(4000);
        assertTrue(overlays().isEmpty());assertEquals("stopped",m.phase);screen.resume();
    }
    @Test public void ringBadgeAndEdgeClamping()throws Exception{
        Bitmap bg=Bitmap.createBitmap(786,1704,Bitmap.Config.ARGB_8888);
        m.getWindow().getDecorView().draw(new Canvas(bg));
        launch();
        int[][] cases={{60,80},{920,80},{60,860},{920,860}};
        int seq=10;
        for(int[] pt:cases){
            seq++;
            assertEquals("ok",request(new JSONObject().put("op","step").put("cue","point")
                    .put("seq",seq).put("n",seq-10).put("label","小票分账").put("revision",m.revision)).getString("ack"));
            assertEquals("ok",request(new JSONObject().put("op","mark")
                    .put("x",pt[0]).put("y",pt[1]).put("seq",seq).put("revision",m.revision)).getString("ack"));
            ServiceTest.idle(120);
            assertEquals(1,overlays().size());
            Pointer.Ring ring=(Pointer.Ring)overlays().get(0);
            WindowManager.LayoutParams lp=(WindowManager.LayoutParams)ring.getLayoutParams();
            assertTrue((lp.flags&WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE)!=0);
            assertTrue((lp.flags&WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE)!=0);
            assertTrue(lp.alpha<=.8f);
            assertEquals(pt[1]<120,ring.placeBelow);
            assertEquals("小票分账",ring.badge);
            int[] at=new int[2];ring.getLocationOnScreen(at);
            assertTrue(at[0]>=0&&at[0]+ring.getWidth()<=786);
            assertTrue(at[1]>=0&&at[1]+ring.getHeight()<=1704);
            int expectX=Math.round(pt[0]*786/1000f),expectY=Math.round(pt[1]*1704/1000f);
            assertEquals(expectX,at[0]+ring.cx);
            assertEquals(expectY,at[1]+ring.cy);
            // 绘制校验（确保顶部、底部、左右边缘均无崩溃或溢出）
            Canvas c=new Canvas(bg.copy(Bitmap.Config.ARGB_8888,true));
            drawWindows(c,overlays());
            ServiceTest.idle(Pointer.FLASH_MS+60);
        }
        screen.resume();
    }
}
