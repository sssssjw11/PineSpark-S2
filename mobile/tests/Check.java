package io.pine.dive;
import java.io.*;
import java.security.KeyStore;
import java.util.*;
import java.awt.image.BufferedImage;
import javax.imageio.ImageIO;
import io.nayuki.qrcodegen.QrCode;

public final class Check {
    static int count=0;
    static void expect(Object actual,Object expected){
        if(!Objects.equals(actual,expected))throw new AssertionError("expected "+expected+", received "+actual);
        count++;
    }
    static void invalid(String s){
        try{Plan.parse(s,null);throw new AssertionError("accepted "+s);}
        catch(IllegalArgumentException ok){count++;}
    }
    static void check(){
        Plan bill=Plan.parse("268元，三个人平摊",null);
        expect(bill.value,"268÷3");expect(bill.result(),"89.33 元");
        expect(bill.share().note(),"2 人各 89.33 元，1 人 89.34 元");
        expect(bill.share().total(),"268.00");
        expect(Plan.parse("改成四个人",bill).share().note(),"每人 67.00 元");
        expect(Plan.parse("0.02 元 3 个人",null).share().note(),"1 人 0.00 元，2 人各 0.01 元");
        int checked=0;
        for(int n=1;n<=100;n++)for(long cents:new long[]{1,2,99,100,101,26800,99999999999L}){
            Plan.Share split=Plan.parse(Plan.Share.money(cents)+"元"+n+"人分",null).share();
            if(split.extra<0||split.extra>=n||split.cents!=cents||
                    (n-split.extra)*split.base+split.extra*(split.base+1)!=cents)
                throw new AssertionError("distribution mismatch");
            checked++;
        }
        expect(checked,700);
        expect(Plan.parse("改成四个人",bill).result(),"67.00 元");
        expect(Plan.parse("268.00元3人平摊",null).result(),"89.33 元");
        expect(Plan.parse("帮我把二百六十八块钱平均分给三个人",null).value,"268÷3");
        expect(Plan.parse("这顿饭花了268，三个人平摊一下",null).value,"268÷3");
        expect(Plan.parse("268.00元3人平摊",null).value,"268÷3");
        expect(Plan.parse("268 3个人",null).result(),"89.33 元");
        expect(Plan.parse("268分成3份",null).result(),"89.33 元");
        expect(Plan.parse("三百六十元六人分",null).result(),"60.00 元");
        expect(Plan.parse("89打八五折",null).result(),"75.65 元");
        expect(Plan.parse("八十九打八五折",null).result(),"75.65 元");
        expect(Plan.parse("帮我算一下三乘以七再加二",null).result(),"23");
        expect(Plan.parse("一百二十八加四十",null).result(),"168");
        expect(Plan.parse("12+3*4-2/2",null).result(),"23");
        expect(Plan.parse("0.1加0.2",null).result(),"0.3");
        expect(Plan.parse("开一个八分钟计时",null).amount,480L);
        expect(Plan.parse("1小时2分3秒",null).amount,3723L);
        expect(Plan.parse("计时480秒",null).amount,480L);
        expect(Plan.parse("日程 2027-01-12 14:00 演示",null).title,"演示");
        expect(Plan.parse("地图 杭州东站",null).value,"杭州东站");
        expect(Plan.parse("打开WiFi",null).kind,Plan.Kind.WIFI);
        expect(Plan.parse("打开显示设置",null).kind,Plan.Kind.DISPLAY);
        expect(Plan.parse("打开蓝牙",null).kind,Plan.Kind.BT);
        java.time.LocalDate day=java.time.LocalDate.of(2026,12,31);
        expect(Spoken.calendar("帮我把明天下午两点半的开题答辩放进日历",null,day),"日程 2027-01-01 14:30 开题答辩");
        expect(Spoken.calendar("下周三上午十点组会",null,day),"日程 2027-01-06 10:00 组会");
        expect(Spoken.calendar("今天晚上八点一刻看电影",null,day),"日程 2026-12-31 20:15 看电影");
        expect(Spoken.calendar("后天14:30去车站",null,day),"日程 2027-01-02 14:30 去车站");
        Plan event=Plan.parse("日程 2027-01-03 14:00 创客分享会",null);
        expect(Spoken.calendar("改到明天下午三点",event,day),"日程 2027-01-01 15:00 创客分享会");
        expect(Plan.parse("改到下午三点",event).value,"2027-01-03 15:00");
        expect(Plan.parse("提前半小时",event).value,"2027-01-03 13:30");
        expect(Plan.parse("延后45分钟",event).value,"2027-01-03 14:45");
        expect(Plan.parse("改到后天",event).title,"创客分享会");
        Plan timer=Plan.parse("计时一个半小时",null);
        expect(timer.amount,5400L);
        expect(Plan.parse("计时两个半小时",null).amount,9000L);
        expect(Plan.parse("计时二十三个半小时",null).amount,84600L);
        invalid("计时二十四个半小时");
        invalid("计时四二九四九六七二九七秒");
        expect(Plan.parse("再少五分钟",timer).amount,5100L);
        expect(Plan.parse("再加三十秒",timer).amount,5430L);
        expect(Plan.parse("计时一分半",null).amount,90L);
        expect(Plan.parse("带我去上海虹桥站",null).value,"上海虹桥站");
        for(String v:new String[]{"","0÷0","100元0人平摊","1/0","授权应用","转账100","268","打开显示设置然后删除","计时0分钟","计时90000秒","日程 2026-02-29 19:00 活动","七个小时后发消息","268元","1+-3"})invalid(v);
        Flight manual=new Flight("2+5",true);
        expect(manual.observe("", "",false,0),Flight.Step.HINT);
        expect(manual.index(),0);expect(manual.observe("2","",false,90000),Flight.Step.WAIT);
        expect(manual.observe("2","",false,90001),Flight.Step.HINT);expect(manual.key(),'+');
        expect(manual.observe("29","",false,90002),Flight.Step.STOP);
        Flight auto=new Flight("2+5",false);
        String visible="";
        for(char c:"2+5".toCharArray()){
            expect(auto.observe(visible,"",false,0),Flight.Step.PRESS);
            expect(auto.key(),c);
            expect(auto.observe(visible,"",false,1),Flight.Step.WAIT);
            visible+=c;
            expect(auto.observe(visible,"",false,2),Flight.Step.WAIT);
        }
        expect(auto.observe("2+5","7",false,3),Flight.Step.PRESS);
        expect(auto.key(),'=');
        expect(auto.observe("7","",true,4),Flight.Step.DONE);
        expect(new Flight("2+5",false).observe("781","",false,0),Flight.Step.STOP);
        Flight timeout=new Flight("1-2",false);
        expect(timeout.observe("","",false,0),Flight.Step.PRESS);
        expect(timeout.observe("","",false,3000),Flight.Step.STOP);
        System.out.println("PASS "+count+" Java assertions");
    }
    public static void main(String[] args)throws Exception{
        if(args.length==0){check();return;}
        KeyStore ks=KeyStore.getInstance("PKCS12");
        char[] pass="pdtest".toCharArray();
        try(InputStream in=new FileInputStream(args[0])){ks.load(in,pass);}
        Link.Host h=new Link.Host(){
            public void code(String s){
                try{
                    QrCode qr=QrCode.encodeText(s,QrCode.Ecc.MEDIUM);
                    int n=(qr.size+8)*7;
                    BufferedImage im=new BufferedImage(n,n,BufferedImage.TYPE_INT_RGB);
                    for(int y=0;y<n;y++)for(int x=0;x<n;x++)
                        im.setRGB(x,y,qr.getModule(x/7-4,y/7-4)?0xff10201c:0xffffffff);
                    ByteArrayOutputStream data=new ByteArrayOutputStream();
                    ImageIO.write(im,"png",data);
                    System.out.println(Base64.getEncoder().encodeToString(data.toByteArray()));
                    System.out.flush();
                }catch(IOException e){throw new RuntimeException(e);}
            }
            public void connected(){}
            public String exchange(String msg)throws Exception{
                String phase=msg.contains("\"stop\"")?"stopped":msg.contains("\"pause\"")?"paused":
                        msg.contains("268.00元3人平摊")?"review":"idle";
                return "{\"ack\":\"ok\",\"phase\":\""+phase+"\",\"revision\":42,\"busy\":false,\"front\":true}";
            }
            public void ended(String reason){}
        };
        new Link(h,()->ks,pass,args[1]).run();
    }
}
