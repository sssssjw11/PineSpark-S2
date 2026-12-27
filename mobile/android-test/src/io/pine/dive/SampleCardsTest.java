package io.pine.dive;

import android.graphics.*;
import java.io.*;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.*;
import static org.junit.Assert.*;

/** Non-personal print fixtures for an actual board camera. No generated answer metadata. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk=35,qualifiers="zh-rCN")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class SampleCardsTest {
    static final int FOREST=0xff16382f,CREAM=0xfffaf9ee,PEACH=0xffffa070,GREEN=0xffcbed9e;
    final Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
    final Bitmap b=Bitmap.createBitmap(960,720,Bitmap.Config.ARGB_8888);
    final Canvas c=new Canvas(b);
    void fill(int color){p.setStyle(Paint.Style.FILL);p.setColor(color);}
    void text(String s,int x,int y,int size,int color,boolean bold){
        fill(color);p.setTypeface(bold?Typeface.DEFAULT_BOLD:Typeface.DEFAULT);p.setTextSize(size);
        assertTrue(s,x+p.measureText(s)<958);
        c.drawText(s,x,y,p);
    }
    void tile(int x,int y,int w,int h,int r,int color){
        fill(color);c.drawRoundRect(x,y,x+w,y+h,r,r,p);
    }
    void save(String name)throws Exception{
        File dir=new File(System.getProperty("pine.evidence"));dir.mkdirs();
        try(FileOutputStream out=new FileOutputStream(new File(dir,"sample-"+name+".png"))){
            assertTrue(b.compress(Bitmap.CompressFormat.PNG,100,out));
        }
    }
    @Test public void packageAndEvent()throws Exception{
        c.drawColor(CREAM);
        tile(40,36,880,644,32,FOREST);
        tile(58,54,844,608,20,CREAM);
        text("山野厨房",101,133,43,FOREST,true);
        text("PINE   /   KITCHEN",618,127,25,FOREST,true);
        tile(102,160,756,3,1,FOREST);
        text("香菇素蒸饺",99,265,72,FOREST,true);
        text("速冻面点    ·    食用说明",104,319,31,FOREST,false);
        fill(PEACH);c.drawCircle(739,298,98,p);
        Path dumpling=new Path();dumpling.moveTo(661,329);
        dumpling.cubicTo(660,222,819,230,815,329);dumpling.quadTo(735,367,661,329);
        fill(CREAM);c.drawPath(dumpling,p);
        p.setStyle(Paint.Style.STROKE);p.setStrokeWidth(6);p.setColor(FOREST);p.setStrokeCap(Paint.Cap.ROUND);
        c.drawPath(dumpling,p);
        for(int i=-2;i<=2;i++)c.drawLine(738+i*20,254+Math.abs(i)*4,738+i*15,278+Math.abs(i)*6,p);
        text("无需解冻，水沸后放入蒸锅。",104,427,34,FOREST,false);
        tile(95,464,772,118,23,GREEN);
        text("保持大火蒸 8 分钟",126,546,59,FOREST,true);
        text("产品原型测试样张    ·    不作为实际烹饪依据",104,629,23,FOREST,false);
        save("timer");
        c.drawColor(FOREST);
        tile(42,38,876,644,39,CREAM);
        text("PINE     /     WORKSHOP",99,130,28,FOREST,true);
        tile(644,89,218,52,26,GREEN);
        text("校园开放日",681,125,26,FOREST,true);
        for(int i=0;i<3;i++){
            fill(i==0?PEACH:i==1?GREEN:FOREST);
            c.drawCircle(739-i*51,311,100-i*17,p);
        }
        text("创客分享会",90,314,91,FOREST,true);
        text("从第一块电路板，聊到第一件作品",97,392,32,FOREST,false);
        tile(96,449,767,3,1,FOREST);
        text("2027 年 5 月 23 日",95,541,53,FOREST,true);
        tile(605,480,258,81,20,PEACH);
        text("14:00 开始",628,535,40,FOREST,true);
        text("地点    创新楼一层报告厅",100,619,31,FOREST,false);
        text("测试海报",723,621,26,FOREST,true);
        save("event");
    }
}
