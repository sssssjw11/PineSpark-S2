package io.pine.dive;

import android.graphics.*;
import android.os.*;
import android.view.*;
import android.widget.*;
import org.json.*;
import java.util.Locale;
import java.util.Random;
import static io.pine.dive.Main.*;

/** No camera permission, network model, overlay permission or touch automation needed.
 * Only marker geometry leaves this view. The camera has to find the orange dot itself.
 */
final class LensCheck extends FrameLayout {
    private final Main m;
    private final Random random=new Random();
    private final View[] refs=new View[4];
    private final TextView title,summary,footer,reset,stop;
    private final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Runnable timeout=this::expired;
    private final int[] xy=new int[8];
    private int side;
    private int tx,ty,last=-1;
    private int foundX,foundY;
    private int distance=-1,round=0;
    private long validUntil;
    private static final float[][] positions={{.24f,.415f},{.73f,.437f},{.40f,.53f},{.69f,.578f},{.32f,.595f},{.54f,.403f}};
    static void begin(Main m){
        if(!m.front||m.dead||!m.paired||m.acting||m.lens!=null)return;
        if(m.getResources().getConfiguration().orientation!=android.content.res.Configuration.ORIENTATION_PORTRAIT
                ||m.isInMultiWindowMode()){m.error("请让手机全屏竖放后再检查");return;}
        m.clearEditor();m.closePanel();m.plan=null;m.shot=null;m.topic=null;
        m.scroll.setVisibility(GONE);
        LensCheck lens=new LensCheck(m);m.lens=lens;
        m.status("calibrate","镜头自检");
        m.addContentView(lens,new ViewGroup.LayoutParams(-1,-1));
        lens.next();
    }
    LensCheck(Main m){
        super(m);this.m=m;
        setWillNotDraw(false);setBackgroundColor(PAPER);setKeepScreenOn(true);
        for(int i=0;i<4;i++){
            refs[i]=new Pointer.Anchor(m,Pointer.MARKS[i]);refs[i].setAlpha(.76f);addView(refs[i]);
        }
        title=m.label("镜头自检",22,INK,true);
        summary=m.label("",15,DIM,false);footer=m.label("",13,DIM,false);
        for(TextView v:new TextView[]{title,summary,footer}){
            v.setGravity(Gravity.CENTER);addView(v);
        }
        summary.setAccessibilityLiveRegion(ACCESSIBILITY_LIVE_REGION_POLITE);
        reset=m.action("换一个点",INK,LIME,this::next);
        stop=m.action("结束自检",PAPER,INK,()->m.stop("已结束镜头自检"));
        addView(reset);addView(stop);
    }
    void next(){
        if(m.lens!=this||round>=50)return;
        int index;
        do{index=random.nextInt(positions.length);}while(index==last);
        last=index;round++;distance=-1;foundX=foundY=0;
        m.revision++;
        summary.setText(m.snug()?"拍全四角，点「测这个点」":"用松果拍全四个角，点「测这个点」");
        footer.setText("本地测量  ·  不保存照片  ·  无需模型");
        title.setText("镜头自检   ·   "+round);
        reset.setEnabled(round<50);
        validUntil=SystemClock.elapsedRealtime()+120000;
        m.ui.removeCallbacks(timeout);m.ui.postDelayed(timeout,120000);
        placeTarget();invalidate();
    }
    private void expired(){if(m.lens==this)m.stop("镜头自检已结束");}
    private void placeTarget(){
        if(last<0)return;
        tx=Math.round(getWidth()*positions[last][0]);ty=Math.round(getHeight()*positions[last][1]);
    }
    @Override protected void onSizeChanged(int w,int h,int oldW,int oldH){
        super.onSizeChanged(w,h,oldW,oldH);
        distance=-1;placeTarget();m.revision++;
    }
    private void put(View view,int x,int y,int w,int h){
        view.measure(MeasureSpec.makeMeasureSpec(w,MeasureSpec.EXACTLY),MeasureSpec.makeMeasureSpec(h,MeasureSpec.EXACTLY));
        view.layout(x,y,x+w,y+h);
    }
    @Override protected void onLayout(boolean changed,int l,int t,int r,int b){
        int w=r-l,h=b-t;
        side=Math.max(24,8*Math.round(w*.094f/8));
        int inset=Math.max(4,m.dp(4)),up=Math.round(.065f*h),down=Math.round(.915f*h);
        for(int i=0;i<4;i++){
            int x=i==0||i==3?inset:w-side-inset;
            int y=(i<2?up:down)-side/2;
            xy[i*2]=x+side/2;xy[i*2+1]=y+side/2;
            put(refs[i],x,y,side,side);
        }
        int gap=w/14;
        put(title,gap,h*11/100,w-2*gap,h*9/100);
        put(summary,gap,h*20/100,w-2*gap,h*10/100);
        put(footer,gap,h*68/100,w-2*gap,h*9/100);
        int bw=(w-2*gap-m.dp(8))/2,bh=Math.max(m.dp(44),Math.min(m.dp(56),h*8/100));
        put(reset,gap,h*78/100,bw,bh);put(stop,w-gap-bw,h*78/100,bw,bh);
        placeTarget();
    }
    @Override protected void onDraw(Canvas canvas){
        super.onDraw(canvas);
        float d=getResources().getDisplayMetrics().density;
        int w=getWidth(),h=getHeight();
        paint.setStyle(Paint.Style.FILL);paint.setColor(0xffeff5ed);
        canvas.drawRoundRect(w*.075f,h*.31f,w*.925f,h*.67f,23*d,23*d,paint);
        paint.setColor(0xffc6d8ce);
        for(int x=w/8;x<w*9/10;x+=Math.max(8,w/13))
            for(int y=h/3;y<h*66/100;y+=Math.max(8,w/13))canvas.drawCircle(x,y,d*1.15f,paint);
        float radius=w*.056f;
        paint.setColor(PAPER);canvas.drawCircle(tx,ty,radius+7*d,paint);
        paint.setColor(0xfffc6124);canvas.drawCircle(tx,ty,radius,paint);
        if(distance>=0){
            paint.setColor(INK);paint.setStrokeWidth(d*3);paint.setStyle(Paint.Style.STROKE);
            canvas.drawCircle(foundX,foundY,radius+3*d,paint);
            canvas.drawLine(tx,ty,foundX,foundY,paint);
            paint.setStyle(Paint.Style.FILL);canvas.drawCircle(foundX,foundY,d*3,paint);
        }
    }
    void report(JSONObject out)throws JSONException{
        if(side<=0||getWidth()<=0||getHeight()<=getWidth()||!isAttachedToWindow())return;
        JSONArray a=new JSONArray();
        for(int n:xy)a.put(n);
        out.put("frame",new JSONObject().put("w",getWidth()).put("h",getHeight()).put("p",a).put("side",side));
        out.put("round",round).put("errorTenths",distance);
    }
    boolean accept(JSONObject cmd){
        if(!m.front||m.lens!=this||!m.paired||cmd.optLong("revision",-1)!=m.revision||
                !isAttachedToWindow()||side==0||SystemClock.elapsedRealtime()>validUntil)return false;
        if("newDot".equals(cmd.optString("op"))){
            if(round>=50||distance<0)return false;
            next();return true;
        }
        if(distance>=0||!(cmd.opt("x") instanceof Integer)||!(cmd.opt("y") instanceof Integer))return false;
        int x=cmd.optInt("x",-1),y=cmd.optInt("y",-1);
        if(x<40||x>960||y<70||y>900)return false;
        foundX=Math.round(getWidth()*x/1000f);foundY=Math.round(getHeight()*y/1000f);
        distance=(int)Math.round(Math.hypot(foundX-tx,foundY-ty)*10/getResources().getDisplayMetrics().density);
        summary.setText(String.format(Locale.ROOT,"定位偏差 %.1f dp",distance/10f));
        footer.setText(distance>120?"偏差偏大，调正手机或避开反光后再测":"深色圈是镜头测得的位置，只测定位偏差");
        m.revision++;invalidate();
        return true;
    }
    void close(){
        m.ui.removeCallbacks(timeout);setKeepScreenOn(false);
        if(getParent() instanceof ViewGroup)((ViewGroup)getParent()).removeView(this);
        m.scroll.setVisibility(VISIBLE);
    }
}
