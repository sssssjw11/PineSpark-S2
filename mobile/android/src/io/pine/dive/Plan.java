package io.pine.dive;

import java.math.BigDecimal;
import java.math.MathContext;
import java.math.RoundingMode;
import java.text.Normalizer;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.time.format.ResolverStyle;
import java.util.*;
import java.util.regex.*;

final class Plan {
    enum Kind { CALC, TIMER, EVENT, MAP, DISPLAY, WIFI, BT }
    static final DateTimeFormatter FMT=DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm",Locale.ROOT)
            .withResolverStyle(ResolverStyle.STRICT);
    final Kind kind;
    final String value, title;
    final long amount;
    private Plan(Kind k,String v,String t,long a){kind=k;value=v;title=t;amount=a;}
    static String digits(String s){
        Matcher m=Pattern.compile("[零〇一二两三四五六七八九十百千]+").matcher(s);
        StringBuffer out=new StringBuffer();
        while(m.find()){
            String x=m.group().replace('两','二').replace('〇','零');
            if(x.length()>10)throw new IllegalArgumentException("数字太长，请用阿拉伯数字");
            long n=0,part=0;
            for(char c:x.toCharArray()){
                int v="零一二三四五六七八九".indexOf(c);
                if(v>=0)part=part*10+v;
                else{n+=(part==0?1:part)*(c=='十'?10:c=='百'?100:1000);part=0;}
            }
            if(n+part>999999999L)throw new IllegalArgumentException("数字太长，请用阿拉伯数字");
            m.appendReplacement(out,String.valueOf(n+part));
        }
        m.appendTail(out);return out.toString();
    }
    static Plan parse(String raw,Plan previous){
        if(raw==null||raw.trim().isEmpty())throw new IllegalArgumentException("说出你想做的事");
        if(raw.length()>180)throw new IllegalArgumentException("请把任务缩短到 180 字以内");
        String s=Normalizer.normalize(raw.trim(),Normalizer.Form.NFKC).replaceAll("[。！？!?]+$","").trim();
        if(s.matches("(?s).*(付款|转账|支付|密码|验证码|删除|下单|发送|登录|授权|发消息).*"))
            throw new IllegalArgumentException("这类操作请在手机上亲自完成");
        String natural=Spoken.calendar(s,previous,java.time.LocalDate.now());
        if(natural!=null)s=natural;
        Matcher m=Pattern.compile("^(?:日程|日历)\\s*(\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2})\\s+(.{1,58})$").matcher(s);
        if(m.matches()){
            long t;
            try{t=LocalDateTime.parse(m.group(1),FMT).atZone(ZoneId.systemDefault()).toInstant().toEpochMilli();}
            catch(RuntimeException bad){throw new IllegalArgumentException("请核对日期和时间");}
            return new Plan(Kind.EVENT,m.group(1),m.group(2).trim(),t);
        }
        if(s.matches("^(?:日程|日历).*"))throw new IllegalArgumentException("格式如 日程 2027-01-12 14:00 开题汇报");
        m=Pattern.compile("^(?:帮我)?(?:导航到|地图搜索|地图|去往|带我去|我想去|带我到)\\s*(.{1,60})$").matcher(s);
        if(m.matches())return new Plan(Kind.MAP,m.group(1),"在地图中搜索",0);
        if(s.matches("(?i)(帮我)?(打开|去|进入)?(手机)?(设置里的|设置中)?(显示|亮度|屏幕亮度|字体大小)(设置|页面)?"))
            return new Plan(Kind.DISPLAY,"显示设置","手动调整亮度或字体",0);
        if(s.matches("(?i)(帮我)?(打开|去)?(wi-?fi|无线局域网|无线网络)(设置|页面)?"))
            return new Plan(Kind.WIFI,"无线网络设置","只打开设置页",0);
        if(s.matches("(帮我)?(打开|去)?蓝牙(设置|页面)?"))return new Plan(Kind.BT,"蓝牙设置","只打开设置页",0);
        String p=digits(s).replaceAll("[,，\\s]","").replace("点",".").replaceAll("^(请)?(帮我|给我|我们)?","");
        p=Spoken.timer(p,previous);
        m=Pattern.compile("^(?:设置|开始|设|定|开|来|改成)?(?:1?个)?(?:计时器?|倒计时|定时)?(?:(\\d+)(?:小时|时))?(?:(\\d+)(?:分钟|分))?(?:(\\d+)秒(?:钟)?)?(?:的)?(?:计时器?|倒计时|定时)?$").matcher(p);
        if(m.matches()&&(m.group(1)!=null||m.group(2)!=null||m.group(3)!=null)){
            long n=0;
            for(int i=1;i<=3;i++)n=n*60+(m.group(i)==null?0:Long.parseLong("0"+limit(m.group(i),5)));
            if(n<=0||n>86400)throw new IllegalArgumentException("计时范围为 1 秒至 24 小时");
            return new Plan(Kind.TIMER,n/60+" 分 "+n%60+" 秒","交给系统时钟",n);
        }
        String aa=digits(s).replaceFirst("^(?:请)?(?:帮我|给我|我们)?(?:把)?(?:这顿饭|这顿|小票)?(?:花了|1共|合计|总共|共计|实付)?","").trim();
        Matcher money=Pattern.compile("^([0-9]{1,9}(?:\\.[0-9]{1,2})?)\\s*(?:元|块钱|块|人民币|[,，]|\\s)\\s*[,，]?\\s*(?:平均分给|平摊给|平分给|平分成|平均分成|分成|由|按|分给|平摊|均分|分)?\\s*([0-9]{1,3})\\s*(?:个人|人|份)\\s*(?:平摊|均分|平分|AA|分摊|分|平均分|1人多少|每人多少钱)?(?:1下)?$",Pattern.CASE_INSENSITIVE).matcher(aa);
        if(money.matches())return split(money.group(1),money.group(2));
        p=p.replaceFirst("^(用计算器)?(帮我)?(算1下|算算|算|计算器|计算|总共|合计|共计|1共|小票|总额)?","")
             .replaceFirst("(等于多少|是多少|多少钱|每人多少|等于)$","");
        m=Pattern.compile("^(?:换成|改成|改为|改|换)?(\\d{1,3})(?:个人|人)(?:平摊|均分|AA|分)?$",Pattern.CASE_INSENSITIVE).matcher(p);
        if(m.matches()&&previous!=null&&previous.kind==Kind.CALC&&previous.title.equals("人均金额"))
            return split(previous.value.split("÷")[0],m.group(1));
        m=Pattern.compile("^([0-9]+(?:\\.[0-9]{1,2})?)(?:由|按|分给|分成|平摊|均分|分)(\\d{1,3})(?:个人|人|份)(?:平摊|均分|AA|分摊|分|平均分|1人多少)?$",Pattern.CASE_INSENSITIVE).matcher(p);
        if(m.matches())return split(m.group(1),m.group(2));
        m=Pattern.compile("^([0-9]+(?:\\.[0-9]{1,2})?)(?:元|块钱|块)?打([0-9])(?:\\.?([0-9]))?折$").matcher(p);
        if(m.matches())return calc(m.group(1)+"×0."+m.group(2)+(m.group(3)==null?"":m.group(3)),"折后金额");
        if(previous!=null&&previous.kind==Kind.CALC&&p.matches("^再?(加|减|乘|除).*"))
            p=pretty(evaluate(previous.value),8)+p;
        p=p.replace("再","").replace("加上","+").replace("加","+").replace("减去","-").replace("减","-")
             .replace("乘以","×").replace("乘","×").replace("除以","÷").replace("除","÷")
             .replace("*","×").replace("/","÷").replace("x","×").replace("X","×").replace("−","-");
        return calc(p,"计算结果");
    }
    private static String limit(String n,int max){if(n.length()>max)throw new IllegalArgumentException("数字过长");return n;}
    private static Plan split(String bill,String people){
        int persons=Integer.parseInt(people);
        if(persons<1||persons>100)throw new IllegalArgumentException("请输入 1 至 100 人");
        BigDecimal total=new BigDecimal(bill);
        if(total.signum()<=0)throw new IllegalArgumentException("实付金额要大于零");
        return calc(total.stripTrailingZeros().toPlainString()+"÷"+persons,"人均金额");
    }
    private static Plan calc(String s,String label){
        if(s.length()>35||!s.matches("[0-9]{1,9}(?:\\.[0-9]{1,8})?(?:[+×÷-][0-9]{1,9}(?:\\.[0-9]{1,8})?){1,6}"))
            throw new IllegalArgumentException("试试「268元三人分」「89打八五折」「计时八分钟」");
        BigDecimal n=evaluate(s);
        if(n.abs().compareTo(new BigDecimal("999999999999"))>0)
            throw new IllegalArgumentException("结果超出显示范围");
        return new Plan(Kind.CALC,s,label,0);
    }
    static BigDecimal evaluate(String s){
        BigDecimal sum=BigDecimal.ZERO, term=BigDecimal.ZERO;
        char op='+';int start=0;
        for(int i=0;i<=s.length();i++){
            if(i<s.length()&&"+-×÷".indexOf(s.charAt(i))<0)continue;
            BigDecimal n=new BigDecimal(s.substring(start,i));
            switch(op){
                case '+':case '-':sum=sum.add(term);term=op=='-'?n.negate():n;break;
                case '×':term=term.multiply(n);break;
                case '÷':if(n.signum()==0)throw new IllegalArgumentException("除数不能为零");
                    term=term.divide(n,MathContext.DECIMAL128);break;
            }
            start=i+1;if(i<s.length())op=s.charAt(i);
        }
        return sum.add(term);
    }
    static String pretty(BigDecimal v,int scale){return v.setScale(scale,RoundingMode.HALF_UP).stripTrailingZeros().toPlainString();}
    boolean isShare(){return kind==Kind.CALC&&title.equals("人均金额");}
    Share share(){
        if(!isShare())throw new IllegalStateException();
        String[] parts=value.split("÷");
        return new Share(new BigDecimal(parts[0]).movePointRight(2).longValueExact(),Integer.parseInt(parts[1]));
    }
    static final class Share {
        final long cents,base;
        final int people,extra;
        Share(long cents,int people){
            this.cents=cents;this.people=people;
            base=cents/people;extra=(int)(cents%people);
        }
        static String money(long cents){return BigDecimal.valueOf(cents,2).toPlainString();}
        String total(){return money(cents);}
        String note(){
            if(extra==0)return "每人 "+money(base)+" 元";
            return (people-extra)+(people-extra>1?" 人各 ":" 人 ")+money(base)+" 元，"+extra+" 人"+
                    (extra>1?"各 ":" ")+money(base+1)+" 元";
        }
    }
    String result(){
        if(kind!=Kind.CALC)return title;
        BigDecimal n=evaluate(value);
        return title.equals("计算结果")?pretty(n,8):n.setScale(2,RoundingMode.HALF_UP).toPlainString()+" 元";
    }
    String raw(){
        switch(kind){
            case EVENT:return "日程 "+value+" "+title;
            case TIMER:return "计时"+amount+"秒";
            case MAP:return "地图 "+value;
            case CALC:return title.equals("人均金额")?value.replace("÷","元")+"人平摊":value;
            default:return value;
        }
    }
}
