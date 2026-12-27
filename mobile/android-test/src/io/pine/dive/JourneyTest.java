package io.pine.dive;
import android.graphics.Rect;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.*;
import static org.robolectric.Shadows.shadowOf;
import static org.junit.Assert.*;
import static io.pine.dive.Journey.*;

@RunWith(RobolectricTestRunner.class)
@Config(sdk={30,35})
public class JourneyTest {
    static Row text(String label,int y,boolean heading){
        return new Row(label,12,y,180,y+54,heading,!heading,false);
    }
    static Page display(String label){
        Page p=new Page(41);
        p.visible.add(text("显示与亮度",25,true));
        if(label!=null)p.visible.add(text(label,360,false));
        return p;
    }
    static Advice stable(Journey j,Page p){
        j.observe(p,0);
        return j.observe(p,500);
    }
    @Test public void requests(){
        assertEquals(Topic.SLEEP,guess("屏幕老是自己黑，怎么让它亮久一点"));
        assertEquals(Topic.SLEEP,guess("想改自动锁屏的时间"));
        assertEquals(Topic.FONT,guess("帮我把字调大"));
        assertEquals(Topic.DARK,guess("想开深色模式"));
        assertEquals(Topic.SCALE,guess("如何调节屏幕缩放"));
        assertEquals(Topic.ROTATE,guess("手机老是横屏"));
        assertEquals(Topic.EYE,guess("帮我找护眼功能"));
        assertNull(guess("先转账再找字体大小"));
        assertNull(guess("打开护眼和自动旋转"));
        assertNull(guess("地图 大字号工厂"));
        assertNull(guess("帮我把268元分给三个人"));
    }
    @Test public void firstTapAndChoice(){
        Journey j=new Journey(Topic.SLEEP);Page p=display("自动锁屏");
        assertEquals(Mode.WAIT,j.observe(p,0).mode);
        assertEquals(Mode.WAIT,j.observe(p,375).mode);
        Advice a=j.observe(p,520);
        assertEquals(Mode.READY,a.mode);
        assertTrue(j.confirm(p,a,570));
        assertFalse(j.confirm(p,a,571));
        assertEquals(Mode.WAIT,j.observe(p,610).mode);
        assertEquals(Mode.STUCK,j.observe(p,3900).mode);
        assertEquals(Mode.STUCK,j.observe(p,4300).mode);
        Page choices=new Page(90);
        choices.visible.add(text("屏幕超时",30,true));
        choices.visible.add(text("30 秒",300,false));choices.visible.add(text("5 分钟",470,false));
        assertEquals(Mode.MANUAL,j.observe(choices,4600).mode);
        assertFalse(j.confirm(choices,a,4800));
    }
    @Test public void recoverWrongPage(){
        Journey j=new Journey(Topic.FONT);
        Page wrong=new Page(14);wrong.visible.add(text("声音和振动",24,true));
        assertEquals(Mode.WRONG,stable(j,wrong).mode);
        Page back=display("显示大小和文字");
        assertEquals(Mode.WAIT,j.observe(back,1300).mode);
        Advice a=j.observe(back,1800);
        assertTrue(j.confirm(back,a,2000));
        Page next=new Page(15);next.hasSlider=true;next.visible.add(text("显示大小和文字",10,true));
        assertEquals(Mode.MANUAL,j.observe(next,2180).mode);
        assertEquals(3,j.observe(next,4200).step);
    }
    @Test public void staleOrAmbiguous(){
        Journey j=new Journey(Topic.FONT);Page original=display("字体大小");
        Advice a=stable(j,original);
        Page other=display("字体大小");other.visible.add(text("其他",260,false));
        assertFalse(j.confirm(other,a,600));
        Page shifted=display(null);shifted.visible.add(text("字体大小",400,false));
        assertFalse(j.confirm(shifted,a,650));
        Page moved=new Page(94);moved.visible.addAll(original.visible);assertFalse(j.confirm(moved,a,700));
        Page duplicate=display("字体大小");duplicate.visible.add(text("字体大小",465,false));
        assertEquals(Mode.UNSURE,j.observe(duplicate,800).mode);
        assertFalse(j.confirm(duplicate,a,900));
        assertEquals(Mode.MANUAL,stable(new Journey(Topic.DARK),display("深色模式")).mode);
        assertEquals(Mode.MANUAL,stable(new Journey(Topic.ROTATE),display("自动旋转")).mode);
        Page bad=display("字体大小");bad.sensitive=true;
        assertEquals(Mode.BLOCK,j.observe(bad,1010).mode);
        assertFalse(j.confirm(bad,a,1100));
    }
    @Test public void visibleLabelsOnly(){
        assertFalse(relevant("13700000001"));
        assertFalse(relevant("账号或邮箱"));
        assertFalse(relevant("请输入密码"));assertTrue(relevant("自动息屏"));
        assertFalse(relevant("家庭网络 5GHz"));assertTrue(relevant("Display size & text"));
        assertEquals(Mode.READY,stable(new Journey(Topic.SLEEP),display("Screen timeout")).mode);
    }
    static AccessibilityNodeInfo node(String cls,String title,int top,int bottom){
        AccessibilityNodeInfo n=AccessibilityNodeInfo.obtain();
        n.setPackageName(SettingsPage.PACKAGE);n.setClassName("android.widget."+cls);
        n.setText(title);n.setVisibleToUser(true);n.setEnabled(true);
        n.setBoundsInScreen(new Rect(18,top,680,bottom));return n;
    }
    static AccessibilityNodeInfo tree(String label,AtomicInteger calls,boolean toggle){
        AccessibilityNodeInfo root=node("FrameLayout",null,0,1500);
        AccessibilityNodeInfo head=node("TextView","显示",34,127);
        shadowOf(root).addChild(head);
        AccessibilityNodeInfo item=node("LinearLayout",null,320,490);item.setClickable(true);
        shadowOf(item).setRefreshReturnValue(true);
        shadowOf(item).setOnPerformActionListener((i,b)->{
            assertEquals(AccessibilityNodeInfo.ACTION_CLICK,i);calls.incrementAndGet();return true;
        });
        AccessibilityNodeInfo title=node("TextView",label,350,430);
        title.setViewIdResourceName("android:id/title");
        shadowOf(item).addChild(title);
        if(toggle){
            AccessibilityNodeInfo sw=node("Switch",null,360,430);sw.setClickable(true);sw.setCheckable(true);
            shadowOf(item).addChild(sw);
        }
        shadowOf(root).addChild(item);return root;
    }
    static SettingsPage inspect(AccessibilityNodeInfo root){return new SettingsPage(root,780,1600,188);}
    @Test public void androidSnapshotAndScopedClick(){
        AtomicInteger calls=new AtomicInteger();
        AccessibilityNodeInfo actual=tree("休眠",calls,false);
        SettingsPage snapshot=inspect(actual);
        assertFalse(snapshot.page.sensitive);assertEquals(2,snapshot.page.visible.size());
        Journey j=new Journey(Topic.SLEEP);Advice advice=stable(j,snapshot.page);
        assertEquals(Mode.READY,advice.mode);assertEquals(0,calls.get());
        SettingsPage fresh=inspect(actual);
        assertTrue(j.confirm(fresh.page,advice,700));
        assertTrue(fresh.click(advice.target));assertEquals(1,calls.get());
        assertFalse(j.confirm(fresh.page,advice,1000));
    }
    @Test public void controlAndInputRefusal(){
        AtomicInteger calls=new AtomicInteger();
        SettingsPage page=inspect(tree("休眠",calls,true));
        Advice a=stable(new Journey(Topic.SLEEP),page.page);
        assertEquals(Mode.MANUAL,a.mode);
        assertFalse(page.click(a.target));
        AccessibilityNodeInfo secret=tree("休眠",calls,false);secret.setPassword(true);
        assertTrue(inspect(secret).page.sensitive);
        AccessibilityNodeInfo other=tree("休眠",calls,false);other.setPackageName("com.example.other");
        assertTrue(inspect(other).page.sensitive);assertEquals(0,calls.get());
    }
}
