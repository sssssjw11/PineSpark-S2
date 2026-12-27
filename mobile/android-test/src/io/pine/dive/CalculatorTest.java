package io.pine.dive;

import android.app.KeyguardManager;
import android.graphics.Rect;
import android.view.accessibility.*;
import org.json.JSONObject;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.*;
import org.robolectric.android.controller.*;
import static org.robolectric.Shadows.shadowOf;
import static org.junit.Assert.*;
import static io.pine.dive.ServiceTest.idle;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35},qualifiers="zh-rCN-w393dp-h852dp-port-xhdpi",shadows={ServiceTest.Source.class})
public class CalculatorTest {
    Main m;
    Pilot pilot;
    ServiceController<Pilot> service;
    ActivityController<Main> app;
    String pkg="com.android.calculator2";
    String input="",result="",pressed="";
    boolean move,duplicate,stall,secret;
    @Before public void start(){
        app=Robolectric.buildActivity(Main.class).setup();
        m=app.get();
        service=Robolectric.buildService(Pilot.class).create();
        pilot=service.get();pilot.onServiceConnected();
        ServiceTest.Source.source=this::fakeWindow;
    }
    @After public void destroy(){
        service.destroy();app.close();ServiceTest.Source.reset();
    }
    void begin(boolean guide){
        m.edit("2+5");m.previewRequest();m.selectMode(guide);
        m.acting=m.external=true;
        m.status("opening","正在打开");
        pilot.runPlan(m,m.plan,pkg,guide);
    }
    AccessibilityNodeInfo text(String cls,String s,String id){
        AccessibilityNodeInfo n=JourneyTest.node(cls,s,0,1400);
        n.setPackageName(pkg);n.setViewIdResourceName(pkg+":id/"+id);
        return n;
    }
    AccessibilityNodeInfo button(char label,int y){
        String id=label=='='?"eq":label=='+'?"op_add":"digit_"+label;
        AccessibilityNodeInfo n=text("Button",String.valueOf(label),id);
        int left=move&&"running".equals(m.phase)?300:88;
        n.setBoundsInScreen(new Rect(left,y,left+90,y+90));n.setClickable(true);
        shadowOf(n).setRefreshReturnValue(true);
        shadowOf(n).setOnPerformActionListener((what,extras)->{
            assertEquals(AccessibilityNodeInfo.ACTION_CLICK,what);pressed+=label;
            if(!stall){
                if(label=='='){input="7";result="7";}
                else input+=label;
            }
            return true;
        });
        return n;
    }
    AccessibilityNodeInfo fakeWindow(){
        AccessibilityNodeInfo root=text("FrameLayout",null,"root");
        AccessibilityNodeInfo expr=text("TextView",input,"formula");
        expr.setPassword(secret);
        shadowOf(root).addChild(expr);
        shadowOf(root).addChild(text("TextView",result,"result"));
        int top=460;
        for(char ch:"2+5=".toCharArray()){
            shadowOf(root).addChild(button(ch,top));
            top+=170;
        }
        if(duplicate)shadowOf(root).addChild(button('2',1320));
        return root;
    }
    @Test public void allSupportedPackages(){
        for(String which:Pilot.SUPPORTED){
            pkg=which;input=result=pressed="";
            begin(false);idle(5200);
            assertEquals("2+5=",pressed);assertEquals("done",m.phase);
            assertFalse(m.acting);assertFalse(pilot.has(m));
        }
    }
    @Test public void manualModeNeverPresses(){
        begin(true);idle(2400);assertEquals("hint",m.phase);assertEquals("",pressed);
        input="2";idle(900);assertEquals(1,m.index);assertEquals("",pressed);
        input="29";idle(650);assertEquals("stopped",m.phase);assertFalse(m.acting);
    }
    @Test public void pauseAndStop()throws Exception{
        begin(false);idle(1350);assertEquals("2",pressed);
        m.command(new JSONObject().put("op","pause"));idle(2200);
        assertEquals("paused",m.phase);assertEquals("2",pressed);
        m.command(new JSONObject().put("op","stop"));idle(8000);
        assertEquals("stopped",m.phase);assertEquals("2",pressed);
    }
    @Test public void oldResultOrSecretOrConflict(){
        result="38";begin(false);idle(2000);assertEquals("stopped",m.phase);
        result="";secret=true;begin(false);idle(1800);assertEquals("stopped",m.phase);
        secret=false;duplicate=true;begin(false);idle(1600);assertEquals("stopped",m.phase);
        assertEquals("",pressed);
    }
    @Test public void movedButtonOrOtherApplication(){
        move=true;begin(false);idle(1500);assertEquals("stopped",m.phase);assertEquals("",pressed);
        move=false;begin(false);idle(1300);assertEquals("2",pressed);
        pkg="org.example.unrelated";idle(840);assertEquals("stopped",m.phase);assertEquals("2",pressed);
    }
    @Test public void timeOutOrLocked(){
        stall=true;begin(false);idle(5100);
        assertEquals("2",pressed);assertEquals("stopped",m.phase);
        stall=false;begin(false);
        shadowOf(pilot.getSystemService(KeyguardManager.class)).setKeyguardLocked(true);
        idle(2700);assertEquals("2",pressed);assertFalse(m.acting);
    }
}
