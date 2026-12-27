package io.pine.dive;

import android.graphics.*;
import android.view.View;
import java.io.*;
import org.json.*;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.shadows.ShadowSettings;
import static org.junit.Assert.*;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class LensTest {
    ActivityController<Main> activity;
    Main m;
    @Before public void start(){
        activity=Robolectric.buildActivity(Main.class).setup();
        m=activity.get();m.paired=true;
        ShadowSettings.setCanDrawOverlays(false);
        LensCheck.begin(m);ServiceTest.idle(240);
    }
    @After public void after(){activity.close();}
    JSONObject poll()throws Exception{return new JSONObject(m.command(new JSONObject().put("op","poll")));}
    static Bitmap screen(Main m){
        Bitmap out=Bitmap.createBitmap(m.lens.getWidth(),m.lens.getHeight(),Bitmap.Config.ARGB_8888);
        m.lens.draw(new Canvas(out));return out;
    }
    @Test public void calibrationIsLocalAndSingleUse()throws Exception{
        JSONObject state=poll();
        assertEquals("calibrate",state.getString("phase"));
        JSONObject f=state.getJSONObject("frame");
        assertEquals(8,f.getJSONArray("p").length());assertEquals(4,f.length());
        assertFalse(state.has("x"));assertFalse(state.has("y"));assertFalse(state.has("target"));
        assertEquals("",state.getString("goal"));assertEquals(-1,state.getInt("errorTenths"));
        Bitmap shot=screen(m);PointerTest.save(shot,"dot");
        File dir=new File(System.getProperty("pine.evidence"));
        try(FileOutputStream o=new FileOutputStream(new File(dir,"dot-"+android.os.Build.VERSION.SDK_INT+".json"))){
            o.write(f.toString().getBytes("UTF-8"));
        }
        long sx=0,sy=0,n=0;
        for(int y=0;y<shot.getHeight();y+=3)for(int x=0;x<shot.getWidth();x+=3){
            if(shot.getPixel(x,y)==0xfffc6124){sx+=x;sy+=y;n++;}
        }
        assertTrue(n>50);
        JSONObject p=new JSONObject().put("op","probe").put("revision",state.getLong("revision"))
                .put("x",Math.round(sx*1000f/n/shot.getWidth())).put("y",Math.round(sy*1000f/n/shot.getHeight()));
        JSONObject status=new JSONObject(m.command(p));assertEquals("ok",status.getString("ack"));
        assertTrue(status.getInt("errorTenths")<=10);
        assertEquals("stale",new JSONObject(m.command(p)).getString("ack"));
        ServiceTest.idle(40);
        PointerTest.save(screen(m),"dot-result");
        JSONObject next=new JSONObject(m.command(new JSONObject().put("op","newDot").put("revision",m.revision)));
        assertEquals(-1,next.getInt("errorTenths"));assertEquals(2,next.getInt("round"));
        assertEquals("stale",new JSONObject(m.command(p)).getString("ack"));
        m.onBackPressed();assertNull(m.lens);assertEquals(View.VISIBLE,m.scroll.getVisibility());
        assertFalse(poll().has("frame"));
    }
    @Test public void suspendAndTimeout()throws Exception{
        assertTrue(poll().has("frame"));
        activity.pause();assertNull(m.lens);assertEquals("stopped",m.phase);activity.resume();
        LensCheck.begin(m);ServiceTest.idle(121000);assertNull(m.lens);assertEquals("stopped",m.phase);
    }
}
