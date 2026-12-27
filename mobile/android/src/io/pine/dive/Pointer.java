package io.pine.dive;

import android.app.KeyguardManager;
import android.content.Context;
import android.graphics.*;
import android.os.*;
import android.provider.Settings;
import android.util.DisplayMetrics;
import android.view.*;
import org.json.*;
import java.util.*;

/**
 * Four optional optical reference points for a camera. Neither AccessibilityService nor
 * screen capture is involved. Each window is small, non-focusable and non-touchable.
 */
final class Pointer {
    // Inner white modules, row-major, OpenCV DICT_4X4_50 IDs 6, 17, 32, 44 clockwise.
    static final int[] MARKS={0x9e2e,0x6600,0x9ecf,0x24e8};
    static final int FLASH_MS=3600;
    private final Main owner;
    private final WindowManager windows;
    private final Handler ui;
    private final ArrayList<View> anchors=new ArrayList<>(4);
    private final Runnable removeFlash=this::reset;
    private View flash;
    int width,height,side;
    long lastMark;
    private int[] agreed;
    Pointer(Main owner){
        this.owner=owner;windows=owner.getWindowManager();ui=owner.ui;
    }
    private int[] bounds(){
        if(Build.VERSION.SDK_INT>=30){
            Rect b=windows.getCurrentWindowMetrics().getBounds();
            return new int[]{b.width(),b.height()};
        }
        DisplayMetrics m=new DisplayMetrics();
        windows.getDefaultDisplay().getRealMetrics(m);
        return new int[]{m.widthPixels,m.heightPixels};
    }
    boolean allowed(){
        KeyguardManager guard=owner.getSystemService(KeyguardManager.class);
        return !owner.dead&&!owner.front&&owner.paired&&owner.wantPointer&&"screen".equals(owner.phase)
                &&Settings.canDrawOverlays(owner)&&!owner.isInMultiWindowMode()
                &&guard!=null&&!guard.isKeyguardLocked();
    }
    static final class Anchor extends View {
        private final int cells;
        private final Paint paint=new Paint();
        Anchor(Context ctx,int bits){super(ctx);cells=bits;setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);}
        @Override protected void onDraw(Canvas c){
            int a=getWidth()/8;
            if(a<=0)return;
            paint.setColor(Color.WHITE);c.drawColor(Color.WHITE);
            paint.setColor(Color.BLACK);c.drawRect(a,a,7*a,7*a,paint);
            paint.setColor(Color.WHITE);
            for(int j=0;j<16;j++)if(((cells>>(15-j))&1)==1){
                int x=(j%4+2)*a,y=(j/4+2)*a;
                c.drawRect(x,y,x+a,y+a,paint);
            }
        }
    }
    static final class Ring extends View {
        final Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
        final int cx,cy;
        final long step;
        final String badge;
        final boolean placeBelow;
        Ring(Context ctx,int x,int y){
            this(ctx,x,y,0,"",false);
        }
        Ring(Context ctx,int x,int y,long step,String badge,boolean placeBelow){
            super(ctx);cx=x;cy=y;
            this.step=step;
            this.badge=badge==null?"":badge.trim();
            this.placeBelow=placeBelow;
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        }
        @Override protected void onDraw(Canvas c){
            float d=getResources().getDisplayMetrics().density;
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(d*6);p.setColor(0xff19362d);c.drawCircle(cx,cy,23*d,p);
            p.setStrokeWidth(d*3);p.setColor(0xffff9036);c.drawCircle(cx,cy,23*d,p);
            p.setStyle(Paint.Style.FILL);p.setColor(0x36ff842a);c.drawCircle(cx,cy,d*20,p);
            p.setColor(0xff19362d);c.drawCircle(cx,cy,d*3.4f,p);
            p.setColor(0xffffd199);c.drawCircle(cx,cy,d*1.8f,p);
            if(badge.isEmpty())return;
            // 绘制森系深墨绿步骤号+安全标签胶囊（智能避让上下边界且绝不越界裁切）
            p.setTextSize(12.5f*d);
            p.setFakeBoldText(true);
            float textW=p.measureText(badge);
            float pillH=26*d;
            float numGap=step>0?22*d:0;
            float padX=10*d;
            float pillW=Math.min(getWidth()-4*d,numGap+textW+padX*2);
            float left=Math.max(2*d,Math.min(getWidth()-pillW-2*d,cx-pillW/2f));
            float top=placeBelow?cy+28*d:cy-28*d-pillH;
            top=Math.max(2*d,Math.min(getHeight()-pillH-2*d,top));
            RectF box=new RectF(left,top,left+pillW,top+pillH);
            p.setStyle(Paint.Style.FILL);p.setColor(0xee19362d);
            c.drawRoundRect(box,pillH/2f,pillH/2f,p);
            p.setStyle(Paint.Style.STROKE);p.setStrokeWidth(1.5f*d);p.setColor(0xffd5f5a8);
            c.drawRoundRect(box,pillH/2f,pillH/2f,p);
            float tx=left+padX;
            if(step>0){
                float nr=9.5f*d;
                float ncx=left+padX+nr-2*d;
                float ncy=top+pillH/2f;
                p.setStyle(Paint.Style.FILL);p.setColor(0xffd5f5a8);
                c.drawCircle(ncx,ncy,nr,p);
                p.setColor(0xff19362d);p.setTextSize(11*d);p.setTextAlign(Paint.Align.CENTER);
                Paint.FontMetrics nfm=p.getFontMetrics();
                c.drawText(String.valueOf(step),ncx,ncy-(nfm.ascent+nfm.descent)/2f,p);
                p.setTextAlign(Paint.Align.LEFT);
                tx=ncx+nr+5*d;
            }
            p.setStyle(Paint.Style.FILL);p.setColor(0xfff5f5ed);p.setTextSize(12.5f*d);
            Paint.FontMetrics fm=p.getFontMetrics();
            float ty=top+pillH/2f-(fm.ascent+fm.descent)/2f;
            String shown=badge;
            float maxTextW=Math.max(12*d,left+pillW-padX-tx);
            if(p.measureText(shown)>maxTextW){
                while(shown.length()>1&&p.measureText(shown+"…")>maxTextW)shown=shown.substring(0,shown.length()-1);
                shown+="…";
            }
            c.drawText(shown,tx,ty,p);
            p.setFakeBoldText(false);
        }
    }
    private WindowManager.LayoutParams layout(int x,int y,int size){
        return layout(x,y,size,size);
    }
    private WindowManager.LayoutParams layout(int x,int y,int w,int h){
        int flags=WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE|WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE|
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN|WindowManager.LayoutParams.FLAG_SECURE;
        WindowManager.LayoutParams lp=new WindowManager.LayoutParams(w,h,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,flags,PixelFormat.TRANSLUCENT);
        lp.gravity=Gravity.TOP|Gravity.LEFT;lp.x=x;lp.y=y;lp.alpha=.78f;
        if(Build.VERSION.SDK_INT>=30)lp.setFitInsetsTypes(0);
        lp.setTitle("松手 · 镜头定位");
        return lp;
    }
    boolean show(){
        close();
        try{
            if(!allowed())return false;
            int[] display=bounds();width=display[0];height=display[1];
            if(width<owner.dp(270)||height<width||height<owner.dp(450))return false;
            side=Math.max(32,Math.round(owner.dp(37)/8f)*8);
            int left=owner.dp(3),right=width-left-side,top=owner.dp(35),bottom=height-owner.dp(51)-side;
            for(int i=0;i<4;i++){
                View mark=new Anchor(owner,MARKS[i]);
                windows.addView(mark,layout(i==0||i==3?left:right,i<2?top:bottom,side));
                anchors.add(mark);
            }
            return true;
        }catch(RuntimeException denied){close();return false;}
    }
    private int[] positions(){
        if(anchors.size()!=4)return null;
        int[] points=new int[8],point=new int[2];
        for(int i=0;i<4;i++){
            View v=anchors.get(i);
            if(!v.isAttachedToWindow()||v.getWidth()!=side||v.getHeight()!=side)return null;
            v.getLocationOnScreen(point);
            points[i*2]=point[0]+side/2;points[i*2+1]=point[1]+side/2;
        }
        if(points[2]-points[0]<width*.68||points[5]-points[1]<height*.58)return null;
        return points;
    }
    private boolean current(){
        if(!allowed())return false;
        int[] screen=bounds();return width==screen[0]&&height==screen[1];
    }
    JSONObject geometry(){
        try{
            if(!current()){close();return null;}
            int[] centers=positions();
            if(centers==null)return null;
            if(agreed!=null&&!Arrays.equals(centers,agreed)){close();return null;}
            agreed=centers;
            JSONArray a=new JSONArray();
            for(int coordinate:agreed)a.put(coordinate);
            return new JSONObject().put("w",width).put("h",height).put("side",side).put("p",a);
        }catch(Exception invalid){close();return null;}
    }
    boolean point(int x,int y,long mark){
        return point(x,y,mark,0,"");
    }
    boolean point(int x,int y,long mark,long step,String badge){
        if(mark<=lastMark||x<25||x>975||y<35||y>950||flash!=null||agreed==null)return false;
        try{
            if(!current()||!Arrays.equals(agreed,positions()))return false;
            int cx=Math.round(x*width/1000f),cy=Math.round(y*height/1000f);
            if(cy<owner.dp(26)||cy>height-owner.dp(40))return false;
            String safeBadge=badge==null?"":badge.trim();
            if(safeBadge.length()>12)safeBadge=safeBadge.substring(0,12);
            boolean hasBadge=!safeBadge.isEmpty();
            boolean placeBelow=cy<owner.dp(96);
            int winW=hasBadge?Math.min(width,owner.dp(176)):owner.dp(68);
            int winH=hasBadge?Math.min(height,owner.dp(106)):owner.dp(68);
            int left=Math.max(0,Math.min(width-winW,cx-winW/2));
            int anchorY=hasBadge?(placeBelow?owner.dp(34):winH-owner.dp(34)):winH/2;
            int top=Math.max(0,Math.min(height-winH,cy-anchorY));
            for(View a:anchors)a.setVisibility(View.INVISIBLE);
            flash=new Ring(owner,cx-left,cy-top,step,safeBadge,placeBelow);
            windows.addView(flash,layout(left,top,winW,winH));
            lastMark=mark;
            ui.postDelayed(removeFlash,FLASH_MS);
            return true;
        }catch(RuntimeException denied){close();return false;}
    }
    private void remove(View view){
        if(view!=null)try{windows.removeViewImmediate(view);}catch(RuntimeException ignored){}
    }
    void reset(){
        ui.removeCallbacks(removeFlash);
        remove(flash);flash=null;
        for(View mark:anchors)mark.setVisibility(View.VISIBLE);
    }
    void close(){
        ui.removeCallbacks(removeFlash);
        remove(flash);flash=null;
        for(View a:anchors)remove(a);
        anchors.clear();agreed=null;
    }
}
