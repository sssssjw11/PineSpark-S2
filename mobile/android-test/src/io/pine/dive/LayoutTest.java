package io.pine.dive;

import android.view.*;
import android.widget.*;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.ActivityController;
import static org.junit.Assert.*;

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=35,qualifiers="zh-rCN-w320dp-h640dp-port-mdpi")
public class LayoutTest {
    static void inspect(View v){
        if(v.getVisibility()!=View.VISIBLE)return;
        if(v.isClickable()&&v instanceof TextView){
            TextView t=(TextView)v;
            if(t.length()>0){
                assertTrue("must be reachable "+t.getText(),v.getWidth()>=36&&v.getHeight()>=40);
                assertTrue("too many lines for "+t.getText(),t.getLineCount()<=3);
                assertTrue("no visible text on "+t.getText(),t.getLayout()!=null&&t.getLineCount()>=1);
            }
        }
        if(v instanceof ViewGroup){
            ViewGroup g=(ViewGroup)v;
            for(int i=0;i<g.getChildCount();i++)inspect(g.getChildAt(i));
        }
    }
    @Test public void smallWithLargeText()throws Exception{
        RuntimeEnvironment.setFontScale(1.35f);
        try(ActivityController<Main> c=Robolectric.buildActivity(Main.class).setup()){
            Main m=c.get();
            ServiceTest.idle(200);SmokeTest.picture(m,"compact");inspect(m.body);
            assertEquals(1,((TextView)InteractionTest.find(m.body,"看屏指路")).getLineCount());
            InteractionTest.tap(m,"小票分账");
            ServiceTest.idle(500);SmokeTest.picture(m,"compact-share");inspect(m.body);
            assertEquals(1,((TextView)InteractionTest.find(m.body,"合计 268.00 元")).getLineCount());
            InteractionTest.tap(m,"用内置算板");ServiceTest.idle(680);
            SmokeTest.picture(m,"compact-pad");inspect(m.body);
            m.stop("ok");m.closePanel();InteractionTest.tap(m,"屏幕老是自己黑");
            ServiceTest.idle(700);inspect(m.body);
            m.paired=true;LensCheck.begin(m);ServiceTest.idle(350);
            SmokeTest.picture(m,"compact-calibration");inspect(m.lens);
        }finally{RuntimeEnvironment.setFontScale(1f);}
    }
}
