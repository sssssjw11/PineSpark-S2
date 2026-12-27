package io.pine.dive;

import android.accessibilityservice.AccessibilityService;
import android.app.KeyguardManager;
import android.content.*;
import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.os.*;
import android.util.DisplayMetrics;
import android.view.*;
import android.view.accessibility.*;
import android.widget.*;
import java.util.*;

/** A separate opt-in accessibility service, scoped to Android Settings only. */
public final class Wayfinder extends AccessibilityService {
    static Wayfinder active;
    private final Handler ui=new Handler(Looper.getMainLooper());
    private final Runnable tick=this::refresh;
    private WindowManager wm;
    private Main owner;
    private Journey journey;
    private Journey.Advice displayed;
    private long began,checkAfter;
    private boolean entered,paused;
    private View ring;
    private LinearLayout bar;
    private String rendered="";
    private int width,height;
    private long serial;
    @Override protected void onServiceConnected(){
        active=this;
        wm=(WindowManager)getSystemService(WINDOW_SERVICE);
    }
    @Override public void onAccessibilityEvent(AccessibilityEvent e){
        if(owner==null||paused)return;
        if(e.getEventType()==AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED){
            displayed=null;hideRing();
            schedule(65);
        }
    }
    @Override public void onInterrupt(){finish("系统中断，指路已结束",false);}
    @Override public boolean onUnbind(Intent intent){onInterrupt();if(active==this)active=null;return super.onUnbind(intent);}
    @Override public void onDestroy(){onInterrupt();if(active==this)active=null;super.onDestroy();}
    void start(Main user, Journey.Topic topic){
        if(owner!=null)finish("已换任务",false);
        owner=user;
        journey=new Journey(topic);entered=paused=false;
        began=SystemClock.uptimeMillis();checkAfter=began+450;
        rendered="";
        schedule(100);
    }
    boolean has(Main user){return owner==user&&journey!=null;}
    private void schedule(long ms){ui.removeCallbacks(tick);if(owner!=null)ui.postDelayed(tick,ms);}
    void finish(String why,boolean acknowledged){
        Main user=owner;
        ui.removeCallbacks(tick);
        owner=null;journey=null;displayed=null;rendered="";
        hideRing();hideBar();
        if(user!=null)user.routeEnd(why,acknowledged);
    }
    void hold(){
        if(owner==null||paused)return;
        paused=true;displayed=null;rendered="";hideRing();
        try{
            measure();
            render(new Journey.Advice(Journey.Mode.PAUSE,null,"暂停中，点继续再看当前页",owner.routeStep));
            schedule(350);
        }catch(RuntimeException ex){finish("暂时无法显示提示，已停止",false);}
    }
    private void resumeGuide(){
        if(owner==null||!paused)return;
        paused=false;
        displayed=null;rendered="";checkAfter=SystemClock.uptimeMillis()+250;
        hideBar();
        schedule(0);
    }
    private int dp(int n){return Math.round(getResources().getDisplayMetrics().density*n);}
    private void measure(){
        DisplayMetrics m=getResources().getDisplayMetrics();
        width=m.widthPixels;height=m.heightPixels;
        if(Build.VERSION.SDK_INT>=30&&wm!=null){
            Rect rect=wm.getCurrentWindowMetrics().getBounds();
            width=rect.width();height=rect.height();
        }
    }
    private boolean locked(){
        KeyguardManager lock=(KeyguardManager)getSystemService(KEYGUARD_SERVICE);
        return lock!=null&&lock.isKeyguardLocked();
    }
    private SettingsPage inspect(){
        if(locked())return null;
        AccessibilityNodeInfo root=getRootInActiveWindow();
        if(!SettingsPage.isSettings(root)||!root.isVisibleToUser())return null;
        return new SettingsPage(root,width,height,dp(124));
    }
    private void refresh(){
        if(owner==null)return;
        try{
            long now=SystemClock.uptimeMillis();
            if(now-began>150000||locked()){finish("设备锁定或超时，指路已结束",false);return;}
            if(now<checkAfter){schedule(100);return;}
            measure();
            if(paused){
                if(!SettingsPage.isSettings(getRootInActiveWindow())){finish("离开设置，指路已结束",false);return;}
                schedule(350);return;
            }
            SettingsPage snap=inspect();
            if(snap==null){
                if(entered||now-began>5500)finish("未在受支持的系统设置中，已停止",false);
                else schedule(120);
                return;
            }
            entered=true;
            Journey.Advice next=journey.observe(snap.page,now);
            if(next.mode==Journey.Mode.BLOCK){finish(next.text,false);return;}
            render(next);
            schedule(270);
        }catch(RuntimeException ex){finish("暂时无法读取设置页，已停止",false);}
    }
    boolean mayPress(long seen){
        return owner!=null&&serial==seen&&!paused&&displayed!=null&&displayed.mode==Journey.Mode.READY;
    }
    boolean press(long seen){
        if(!mayPress(seen))return false;
        if(SystemClock.uptimeMillis()-began>150000){finish("指路已超时，请重新发起",false);return false;}
        try{
            measure();
            SettingsPage fresh=inspect();
            if(fresh==null){finish("已离开设置，取消本次点击",false);return false;}
            Journey.Advice onScreen=displayed;
            if(!journey.confirm(fresh.page,onScreen,SystemClock.uptimeMillis())){
                displayed=null;rendered="";hideRing();hideBar();schedule(0);return false;
            }
            displayed=null;hideRing();hideBar();rendered="";
            if(!fresh.click(onScreen.target)){
                finish("无法确认入口，请自行操作",false);return false;
            }
            checkAfter=SystemClock.uptimeMillis()+260;
            render(new Journey.Advice(Journey.Mode.WAIT,null,"等下一页打开",onScreen.step));
            schedule(150);
            return true;
        }catch(RuntimeException ex){finish("页面已变化，取消本次点击",false);return false;}
    }
    private void remove(View v){
        if(v!=null&&wm!=null)try{wm.removeViewImmediate(v);}catch(RuntimeException ignored){}
    }
    private void hideRing(){remove(ring);ring=null;}
    private void hideBar(){remove(bar);bar=null;}
    private WindowManager.LayoutParams layout(int w,int h,boolean touch){
        int flags=WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE|WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL|
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN;
        if(!touch)flags|=WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE;
        WindowManager.LayoutParams lp=new WindowManager.LayoutParams(w,h,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,flags,PixelFormat.TRANSLUCENT);
        lp.gravity=Gravity.LEFT|Gravity.TOP;
        lp.setTitle("松手 · 设置指路");
        return lp;
    }
    private GradientDrawable pill(int bg,int radius){
        GradientDrawable s=new GradientDrawable();s.setColor(bg);s.setCornerRadius(dp(radius));return s;
    }
    private TextView caption(String text,int color,int size){
        TextView t=new TextView(this);t.setText(text);t.setTextSize(size);t.setTextColor(color);
        t.setGravity(Gravity.CENTER_VERTICAL);t.setIncludeFontPadding(false);
        t.setTypeface(Typeface.DEFAULT_BOLD);return t;
    }
    private void addButton(String label,int bg,Runnable job){
        TextView b=caption(label,Main.INK,13);
        b.setMinWidth(dp(50));b.setMinimumHeight(dp(46));
        b.setGravity(Gravity.CENTER);b.setBackground(pill(bg,14));
        b.setPadding(dp(10),dp(9),dp(10),dp(9));b.setOnClickListener(v->job.run());
        b.setAccessibilityDelegate(new View.AccessibilityDelegate(){
            @Override public void onInitializeAccessibilityNodeInfo(View v,AccessibilityNodeInfo info){
                super.onInitializeAccessibilityNodeInfo(v,info);info.setClassName(Button.class.getName());
            }
        });
        LinearLayout.LayoutParams params=new LinearLayout.LayoutParams(-2,-2);params.leftMargin=dp(6);
        bar.addView(b,params);
    }
    private void render(Journey.Advice advice){
        String signature=advice.code()+":"+width+"x"+height;
        if(rendered.equals(signature)&&bar!=null&&displayed!=null)return;
        rendered=signature;displayed=advice;
        long ticket=++serial;
        hideBar();hideRing();
        Journey.Row target=advice.target;
        if(target!=null){
            int left=Math.max(0,target.x1-dp(10)),top=Math.max(0,target.y1-dp(7));
            int right=Math.min(width,target.x2+dp(10)),bottom=Math.min(height,target.y2+dp(7));
            if(right>left&&bottom>top){
                ring=new View(this);
                GradientDrawable bg=pill(0x18ef672c,14);bg.setStroke(dp(3),0xfff47537);
                ring.setBackground(bg);
                WindowManager.LayoutParams lp=layout(right-left,bottom-top,false);
                lp.x=left;lp.y=top;wm.addView(ring,lp);
            }
        }
        bar=new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(12),dp(9),dp(8),dp(9));bar.setBackground(pill(Main.INK,19));
        TextView copy=caption(advice.text,Main.PAPER,14);
        copy.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        bar.addView(copy,new LinearLayout.LayoutParams(0,-2,1));
        if(advice.mode==Journey.Mode.READY)addButton("帮我点",Main.LIME,()->press(ticket));
        if(advice.mode==Journey.Mode.PAUSE)addButton("继续",Main.LIME,this::resumeGuide);
        if(advice.mode==Journey.Mode.MANUAL)addButton("已找到",Main.LIME,()->finish("已找到，请自行选择",true));
        addButton("停止",Main.ORANGE,()->finish("已停止设置指路",false));
        WindowManager.LayoutParams bp=layout(Math.min(width-dp(20),dp(500)),WindowManager.LayoutParams.WRAP_CONTENT,true);
        boolean bottom=target!=null?target.y1<height/2:advice.mode==Journey.Mode.MANUAL;
        bp.gravity=Gravity.CENTER_HORIZONTAL|(bottom?Gravity.BOTTOM:Gravity.TOP);
        bp.y=dp(bottom?64:46);
        wm.addView(bar,bp);
        owner.routeUpdate(advice,ticket);
    }
}
