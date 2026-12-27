package io.pine.dive;

import android.graphics.*;
import android.view.*;
import android.widget.*;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.*;
import java.io.*;
import static org.junit.Assert.*;

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi")
public class SmokeTest {
    static void picture(Main m, String name) throws Exception {
        View v=m.getWindow().getDecorView();
        int w=v.getWidth(), h=v.getHeight();
        assertTrue("no layout",w>0&&h>0);
        Bitmap b=Bitmap.createBitmap(w,h,Bitmap.Config.ARGB_8888);
        v.draw(new Canvas(b));
        File dir=new File(System.getProperty("pine.evidence"));
        dir.mkdirs();
        try(FileOutputStream out=new FileOutputStream(new File(dir,name+"-"+android.os.Build.VERSION.SDK_INT+".png"))){
            b.compress(Bitmap.CompressFormat.PNG,100,out);
        }
    }
    @Test public void launchAndRender() throws Exception{
        try(ActivityController<Main> c=Robolectric.buildActivity(Main.class).setup()){
            Main m=c.get();
            assertTrue(m.front);
            assertEquals("idle",m.phase);
            picture(m,"home");
            InteractionTest.tap(m,"屏幕老是自己黑");
            ServiceTest.idle(800);
            picture(m,"route");
            m.onBackPressed();
            InteractionTest.tap(m,"小票分账");
            ServiceTest.idle(800);
            picture(m,"bill");
            InteractionTest.tap(m,"用内置算板");
            ServiceTest.idle(800);
            InteractionTest.tap(m,"2");
            InteractionTest.tap(m,"6");
            ServiceTest.idle(400);
            picture(m,"pad");
            m.stop("结束");m.closePanel();m.paired=true;m.board.setText("● 松果在线");
            Home.refresh(m);m.scroll.scrollTo(0,0);ServiceTest.idle(600);picture(m,"connected");
            InteractionTest.tap(m,"小票分账");InteractionTest.tap(m,"增加一人");assertEquals(4,m.shot.count);
            ServiceTest.idle(700);picture(m,"capture");
            m.edit("日程 2027-05-23 14:00 创客分享会");m.previewRequest();
            m.edit("提前半小时");m.previewRequest();
            ServiceTest.idle(650);picture(m,"reschedule");
        }
    }
}
