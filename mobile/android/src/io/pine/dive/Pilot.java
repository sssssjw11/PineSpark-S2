package io.pine.dive;

import android.accessibilityservice.AccessibilityService;
import android.app.KeyguardManager;
import android.content.*;
import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.os.*;
import android.view.*;
import android.view.accessibility.*;
import android.widget.*;
import java.util.*;

public final class Pilot extends AccessibilityService {
    static Pilot active;
    static final String[] SUPPORTED={"com.google.android.calculator","com.android.calculator2","com.miui.calculator"};
    final Handler clock=new Handler(Looper.getMainLooper());
    private Main owner;
    private String target;
    private Flight path;
    private long started;
    private long wake;
    private boolean entered,pressedEquals,paused;
    private WindowManager wm;
    private View ring;
    private TextView stop;
    private final Runnable tick=this::check;
    @Override protected void onServiceConnected(){active=this; wm=(WindowManager)getSystemService(WINDOW_SERVICE);}
    @Override public void onInterrupt(){finish(false,"系统中断，任务已停止");}
    @Override public boolean onUnbind(Intent i){onInterrupt();if(active==this)active=null;return super.onUnbind(i);}
    @Override public void onDestroy(){onInterrupt();if(active==this)active=null;super.onDestroy();}
    @Override public void onAccessibilityEvent(AccessibilityEvent e){
        if(path==null||!target.contentEquals(e.getPackageName()==null?"":e.getPackageName()))return;
        if(e.getEventType()==AccessibilityEvent.TYPE_VIEW_CLICKED){
            AccessibilityNodeInfo n=e.getSource();
            if(n!=null&&'='==symbol(n)&&path.key()=='=')pressedEquals=true;
        }
    }
    boolean has(Main who){return owner==who&&path!=null;}
    void runPlan(Main src,Plan p,String pkg,boolean guide){
        if(!Arrays.asList(SUPPORTED).contains(pkg)||p.kind!=Plan.Kind.CALC)return;
        finish(false,"已换任务");owner=src;target=pkg;
        path=new Flight(p.value,guide);paused=false;entered=false;pressedEquals=false;
        started=SystemClock.uptimeMillis();wake=started+1100;
        clock.postDelayed(tick,300);
    }
    void pause(){if(path!=null){paused=true;hideRing();if(stop!=null)stop.setText("已暂停   ·   结束");}}
    void finish(boolean success,String reason){
        Main user=owner;path=null;owner=null;clock.removeCallbacks(tick);hideRing();
        if(stop!=null){remove(stop);stop=null;}
        if(user!=null)user.externalEnd(success,reason);
    }
    private void remove(View v){try{wm.removeViewImmediate(v);}catch(Exception ignored){}}
    private void hideRing(){if(ring!=null){remove(ring);ring=null;}}
    private int dp(int v){return Math.round(v*getResources().getDisplayMetrics().density);}
    private WindowManager.LayoutParams layout(int w,int h,boolean touch){
        int flags=WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE|WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL;
        if(!touch)flags|=WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE;
        WindowManager.LayoutParams lp=new WindowManager.LayoutParams(w,h,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,flags,PixelFormat.TRANSLUCENT);
        lp.gravity=Gravity.TOP|Gravity.LEFT;return lp;
    }
    private void mark(AccessibilityNodeInfo n){
        Rect r=new Rect();n.getBoundsInScreen(r);
        if(stop==null){
            stop=new TextView(this);stop.setTextColor(Color.WHITE);stop.setTextSize(14);
            stop.setGravity(Gravity.CENTER);
            GradientDrawable d=new GradientDrawable();d.setCornerRadius(dp(24));d.setColor(0xff703821);stop.setBackground(d);
            stop.setOnClickListener(v->finish(false,"已停止，不再按键"));
            WindowManager.LayoutParams lp=layout(dp(166),dp(46),true);
            lp.x=dp(12);lp.y=dp(6);wm.addView(stop,lp);
        }
        stop.setText((path.guide?"指路  ":"代按  ")+path.key()+"    ■ 停止");
        hideRing();
        ring=new View(this);
        GradientDrawable d=new GradientDrawable();d.setStroke(dp(3),0xffed722e);d.setColor(0x20ff9f30);
        d.setCornerRadius(dp(30));ring.setBackground(d);
        WindowManager.LayoutParams lp=layout(r.width(),r.height(),false);
        int[] scr=new int[2],win=new int[2];stop.getLocationOnScreen(scr);stop.getLocationInWindow(win);
        WindowManager.LayoutParams st=(WindowManager.LayoutParams)stop.getLayoutParams();
        lp.x=r.left-(scr[0]-win[0]-st.x);lp.y=r.top-(scr[1]-win[1]-st.y);
        wm.addView(ring,lp);
    }
    private static String id(AccessibilityNodeInfo n){
        String s=n.getViewIdResourceName();
        return s==null?"":s.substring(s.lastIndexOf('/')+1).toLowerCase(Locale.ROOT);
    }
    private static char symbol(AccessibilityNodeInfo n){
        String s=id(n);
        if(s.matches("(digit_|btn_|button_)[0-9]"))return s.charAt(s.length()-1);
        switch(s){
            case "op_add":case "btn_plus":return '+';
            case "op_sub":case "btn_minus":return '-';
            case "op_mul":case "btn_mul":return '×';
            case "op_div":case "btn_div":return '÷';
            case "dec_point":case "btn_dot":return '.';
            case "eq":case "btn_equal":case "btn_equals":return '=';
        }
        String view=Objects.toString(n.getClassName(),"");
        if(!view.endsWith("Button")||n.isEditable()||n.isCheckable())return 0;
        String t=Flight.norm(Objects.toString(n.getText(),""));
        return t.length()==1&&"0123456789.+=×÷-".contains(t)?t.charAt(0):0;
    }
    private static final class Seen {
        AccessibilityNodeInfo button; int hits,count;
        String expr=null,answer="";
        boolean unsafe;
    }
    private void read(AccessibilityNodeInfo n,Seen s,int depth){
        if(n==null||s.unsafe||!n.isVisibleToUser())return;
        if(depth>28||++s.count>280||n.isPassword()||n.getChildCount()>160||
                (Build.VERSION.SDK_INT>=34&&n.isAccessibilityDataSensitive())||
                !target.equals(String.valueOf(n.getPackageName()))){s.unsafe=true;return;}
        String name=id(n);
        if(name.matches("formula|formula_view|expression|expression_view|input|display_formula|calculator_display")){
            String expr=Objects.toString(n.getText(),"");
            if(s.expr!=null&&!s.expr.equals(expr))s.unsafe=true;
            s.expr=expr;
        }
        if(name.matches("result|result_final|result_view|display_result|result_preview")&&n.getText()!=null)
            s.answer=n.getText().toString();
        if(n.isEnabled()&&!n.isEditable()&&!n.isCheckable()&&n.isClickable()&&symbol(n)==path.key()){
            s.button=n;s.hits++;
        }
        for(int i=0;i<n.getChildCount();i++)read(n.getChild(i),s,depth+1);
    }
    private void check(){
        try{scan();}catch(RuntimeException ex){finish(false,"系统界面暂不可用，已停止");}
    }
    private boolean locked(){
        KeyguardManager kg=getSystemService(KeyguardManager.class);
        return kg!=null&&kg.isKeyguardLocked();
    }
    private void scan(){
        if(path==null)return;
        if(locked()){finish(false,"手机锁定，停止按键");return;}
        long now=SystemClock.uptimeMillis();
        if(now-started>90000){finish(false,"操作超时，已停止");return;}
        AccessibilityNodeInfo root=getRootInActiveWindow();
        if(root==null||!root.isVisibleToUser()||!target.equals(String.valueOf(root.getPackageName()))){
            if(entered||now-started>4200){finish(false,"已离开计算器，停止按键");return;}
            clock.postDelayed(tick,200);return;
        }
        if(now<wake){clock.postDelayed(tick,140);return;}
        entered=true;
        if(paused){clock.postDelayed(tick,240);return;}
        Seen s=new Seen();read(root,s,0);
        if(s.unsafe||s.expr==null){finish(false,"无法核对当前算式，请用内置算板");return;}
        Flight.Step what=path.observe(s.expr,s.answer,pressedEquals,now);
        pressedEquals=false;
        if(what==Flight.Step.STOP){finish(false,path.reason);return;}
        if(what==Flight.Step.DONE){finish(true,"已核对计算器结果");return;}
        if(what==Flight.Step.HINT||what==Flight.Step.PRESS){
            if(s.hits!=1){finish(false,"未找到唯一按键，已停止");return;}
            Rect initial=new Rect();s.button.getBoundsInScreen(initial);
            if(initial.isEmpty()||s.button.getWindowId()!=root.getWindowId()){finish(false,"按键不可见，已停止");return;}
            mark(s.button);
            owner.externalProgress(path.index(),path.key());
            if(what==Flight.Step.PRESS){
                AccessibilityNodeInfo latest=getRootInActiveWindow();
                if(latest==null||!target.equals(String.valueOf(latest.getPackageName()))||latest.getWindowId()!=root.getWindowId()){
                    finish(false,"窗口已切换");return;
                }
                Seen again=new Seen();read(latest,again,0);
                Rect current=new Rect();
                if(again.unsafe||again.hits!=1||!s.expr.equals(again.expr)||!again.button.refresh()){
                    finish(false,"按键状态变化，已停止");return;
                }
                again.button.getBoundsInScreen(current);
                if(locked()||!initial.equals(current)||again.button.getWindowId()!=root.getWindowId()||
                        !target.equals(String.valueOf(again.button.getPackageName()))||!again.button.isEnabled()||
                        !again.button.isClickable()||again.button.isCheckable()||again.button.isEditable()||again.button.isPassword()||
                        !again.button.isVisibleToUser()||symbol(again.button)!=path.key()||
                        !again.button.performAction(AccessibilityNodeInfo.ACTION_CLICK)){
                    finish(false,"按键状态变化，已停止");return;
                }
            }
        }
        clock.postDelayed(tick,what==Flight.Step.PRESS?425:245);
    }
}
