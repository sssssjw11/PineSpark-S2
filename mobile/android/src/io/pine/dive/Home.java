package io.pine.dive;

import android.graphics.*;
import android.view.*;
import android.widget.*;
import java.time.LocalDate;
import static io.pine.dive.Main.*;

/** Home screen. The drawings are scalable native paths, including the focus-ring motif. */
final class Home {
    private Home(){}
    static void refresh(Main m){
        if(m.dead||m.home==null)return;
        int visible=m.home.getVisibility();m.body.removeView(m.home);
        build(m);m.home.setVisibility(visible);
    }
    static void build(Main m){
        LinearLayout home=m.stack(false);m.home=home;m.put(m.body,home,3);
        LinearLayout title=m.stack(true);m.put(home,title,0);
        m.cell(title,m.label(m.paired?"常用任务":"试一句",18,INK,true),true,0);
        m.cell(title,m.action("使用说明",DIM,BG,m::help),false,0);
        LinearLayout feature=m.stack(true);m.fill(feature,0xffe0eed1,22);
        feature.setPadding(m.dp(17),m.dp(14),m.dp(9),m.dp(14));
        LinearLayout copy=m.stack(false);
        m.put(copy,m.label("设置指路",12,0xff3b6047,true),0);
        m.put(copy,m.label("屏幕老是自己黑",19,INK,true),7);
        m.put(copy,m.label(m.snug()?"找休眠时间 →":"带我找休眠时间    →",14,0xff3b6047,false),7);
        m.cell(feature,copy,true,0);
        feature.addView(new Art(m,0),new LinearLayout.LayoutParams(m.dp(93),m.dp(90)));
        bind(m,feature,"屏幕老是自己黑，想让它亮久点");
        m.put(home,feature,2);

        LinearLayout row=m.stack(true);m.put(home,row,10);
        tile(m,row,1,"小票分账",m.paired?"拍小票，人数可改":"268 元三个人分",m.paired?"拍小票，三个人分":"268元三个人平摊",0);
        tile(m,row,2,"包装计时",m.paired?"读包装上的时长":"计时八分钟",m.paired?"看包装，帮我计时":"计时八分钟",10);
        row=m.stack(true);m.put(home,row,10);
        tile(m,row,3,"海报日程",m.paired?"拍活动标题与时间":"明天下午的分享会",
                m.paired?"拍海报，放进日历":"日程 "+LocalDate.now().plusDays(1)+" 14:00 创客分享会",0);
        tile(m,row,4,"地图搜索","带我去杭州东站","地图 杭州东站",10);
        LinearLayout peek=m.stack(true);m.put(home,peek,12);
        m.fill(peek,PAPER,19);m.pad(peek,14,12);
        peek.addView(new Art(m,5),new LinearLayout.LayoutParams(m.dp(44),m.dp(44)));
        LinearLayout hints=m.stack(false);m.cell(peek,hints,true,11);
        m.put(hints,m.label("别的应用里找不到入口？",15,INK,true),0);
        m.put(hints,m.label("用松果镜头看屏幕，圈出下一步",12,DIM,false),3);
        m.cell(peek,m.label("›",26,DIM,false),false,5);
        peek.setFocusable(true);peek.setOnClickListener(v->{
            m.edit("我想找收藏夹，下一步点哪里");
            m.closePanel();m.status("editing","正在编辑");m.announce("改成自己的目标，再点「看屏指路」。");
            m.scroll.smoothScrollTo(0,0);m.request.requestFocus();
        });
        TextView foot=m.label(m.paired?"松果已就绪  ·  在板端确认后才发送照片":"配对后可用实物拍摄  ·  手机不传系统截图",12,DIM,false);
        foot.setGravity(Gravity.CENTER);m.put(home,foot,11);
        if(m.paired){
            m.put(home,m.action("面对面指路  ·  点松果，手机亮圈",INK,LIME,()->Optics.localOffer(m)),9);
            m.put(home,m.action("镜头自检  ·  检查手机和松果的位置",INK,PALE,()->LensCheck.begin(m)),9);
        }
        else m.put(home,m.action("添加下拉快捷按钮「松手说话」",INK,PALE,()->AskTile.add(m)),9);
    }
    private static void bind(Main m,View v,String query){
        v.setFocusable(true);
        v.setOnClickListener(it->{m.edit(query);m.previewRequest();});
    }
    private static void tile(Main m,LinearLayout row,int kind,String title,String note,String query,int gap){
        LinearLayout card=m.stack(false);m.fill(card,PAPER,19);m.pad(card,15,11);
        LinearLayout glyph=m.stack(true);m.put(card,glyph,0);
        glyph.addView(new Art(m,kind),new LinearLayout.LayoutParams(m.dp(37),m.dp(36)));
        TextView arrow=m.label("↗",17,0xff537264,false);arrow.setGravity(Gravity.END|Gravity.CENTER_VERTICAL);
        m.cell(glyph,arrow,true,0);
        m.put(card,m.label(title,16,INK,true),9);
        m.put(card,m.label(note,12,DIM,false),4);
        bind(m,card,query);
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(0,-1,1);lp.leftMargin=m.dp(gap);
        row.addView(card,lp);
    }

    static class Art extends View {
        final int kind;final Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
        Art(Main m,int k){super(m);kind=k;p.setStrokeCap(Paint.Cap.ROUND);p.setStrokeJoin(Paint.Join.ROUND);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);}
        void paint(int c,float width){p.setColor(c);p.setStyle(width>0?Paint.Style.STROKE:Paint.Style.FILL);p.setStrokeWidth(width);}
        void rect(Canvas c,float a,float b,float x,float y,float r,int color,float w){
            paint(color,w);c.drawRoundRect(a,b,x,y,r,r,p);
        }
        void line(Canvas c,float x,float y,float x2,float y2,int color,float weight){
            paint(color,weight);c.drawLine(x,y,x2,y2,p);
        }
        void dot(Canvas c,float x,float y,float r,int color,float weight){
            paint(color,weight);c.drawCircle(x,y,r,p);
        }
        void poly(Canvas c,int col,float weight,float... v){
            Path shape=new Path();shape.moveTo(v[0],v[1]);
            for(int i=2;i<v.length;i+=2)shape.lineTo(v[i],v[i+1]);
            shape.close();paint(col,weight);c.drawPath(shape,p);
        }
        @Override protected void onDraw(Canvas c){
            float sc=Math.min(getWidth(),getHeight())/100f;
            c.translate((getWidth()-100*sc)/2,(getHeight()-100*sc)/2);c.scale(sc,sc);
            if(kind==0){
                c.save();c.rotate(11,48,52);
                rect(c,24,8,77,96,10,0xff8fb59b,0);
                rect(c,20,4,73,92,10,INK,0);
                rect(c,24,8,69,88,7,0xfffdfbf0,0);
                line(c,41,13,51,13,INK,3);
                rect(c,29,24,64,35,4,PALE,0);
                dot(c,34,29,2.3f,INK,0);line(c,42,29,57,29,MID_GREEN,2.3f);
                rect(c,29,40,64,53,4,LIME,0);
                dot(c,34,46,2.3f,INK,0);line(c,42,46,54,46,INK,2.3f);
                rect(c,29,58,64,69,4,PALE,0);
                dot(c,34,63,2.3f,MID_GREEN,0);line(c,42,63,54,63,MID_GREEN,2.3f);
                line(c,40,83,51,83,INK,2);
                c.restore();
                dot(c,60,48,18,0xffff782e,3.6f);
                float[] mouse={61,47,92,62,79,66,86,79,79,83,71,70,62,79};
                poly(c,ORANGE,0,mouse);poly(c,INK,2.5f,mouse);
                line(c,8,28,15,30,INK,2.5f);line(c,15,15,19,21,INK,2.5f);
                dot(c,84,21,4,INK,0);
            } else if(kind==1){
                poly(c,0xffe8f2da,0,18,9,78,9,78,88,64,80,48,88,34,80,18,88);
                poly(c,INK,5,18,9,78,9,78,88,64,80,48,88,34,80,18,88);
                line(c,32,27,63,27,INK,5);line(c,32,41,52,41,INK,5);
                dot(c,72,66,22,ORANGE,0);dot(c,72,66,22,INK,4);
                line(c,62,66,82,66,INK,4);dot(c,72,57,2.8f,INK,0);dot(c,72,75,2.8f,INK,0);
            } else if(kind==2){
                dot(c,47,55,34,0xfffbe0ca,0);dot(c,47,55,34,INK,5);
                line(c,47,7,47,18,INK,6);line(c,38,7,56,7,INK,5);
                line(c,73,27,81,18,INK,5);line(c,47,55,60,36,INK,5);
                dot(c,47,55,5,INK,0);
                paint(0xffef733b,5);c.drawArc(23,31,71,79,-84,78,false,p);
            } else if(kind==3){
                rect(c,12,16,88,87,12,PAPER,0);rect(c,12,16,88,87,12,INK,5);
                line(c,12,37,88,37,INK,5);line(c,32,7,32,23,INK,6);line(c,68,7,68,23,INK,6);
                dot(c,33,55,5,INK,0);dot(c,51,55,5,INK,0);dot(c,33,71,5,INK,0);
                dot(c,71,70,17,LIME,0);line(c,63,70,69,76,INK,4);line(c,69,76,80,62,INK,4);
            } else if(kind==4){
                paint(INK,5);c.drawOval(11,69,86,92,p);
                Path pin=new Path();pin.moveTo(49,79);pin.cubicTo(40,70,18,50,18,34);
                pin.cubicTo(18,-2,80,-2,80,34);pin.cubicTo(80,50,58,70,49,79);
                paint(ORANGE,0);c.drawPath(pin,p);paint(INK,5);c.drawPath(pin,p);
                dot(c,49,35,12,PAPER,0);dot(c,49,35,12,INK,4);
            } else {
                rect(c,6,21,94,80,15,INK,0);dot(c,46,50,22,LIME,0);dot(c,46,50,16,INK,0);
                dot(c,40,45,5,PAPER,0);dot(c,79,34,5,ORANGE,0);line(c,77,66,84,66,MID_GREEN,4);
            }
        }
        static final int MID_GREEN=0xff7e9c87;
    }
}
