package io.pine.dive;

import java.time.*;
import java.time.temporal.TemporalAdjusters;
import java.util.Locale;
import java.util.regex.*;

/** Local, calendar-aware transcription edits. Never guess ambiguous 12-hour speech. */
final class Spoken {
    private static final String DAY="(今天|明天|后天|大后天|(?:下|本|这)?(?:周|星期)[一二三四五六日天])";
    private static final String NUM="[零〇一二两三四五六七八九十0-9]{1,3}";
    private static final Pattern REQUEST=Pattern.compile(
            "^(?:(?:请|麻烦)?(?:你)?(?:帮我|替我|给我)?(?:加个日程|添加日程|建个日程|新建日程|记一下|提醒我|记住|记录|记个|定个|日程|日历)?(?:把)?)"+
            "(改成|改到|改为|换到|挪到|调整到)?"+DAY+"?"+
            "(?:(凌晨|早上|上午|中午|下午|傍晚|晚上|今晚|早晨)?("+NUM+")"+
            "(点钟?|时|:)(半|一刻|三刻|"+NUM+")?(?:分)?(?:钟)?)?"+
            "(?:的|提醒我)?(.{0,58})$");
    private static final Pattern SHIFT=Pattern.compile(
            "^(?:把)?(?:这个)?(?:日程|活动|会议)?(?:往)?(提前|推迟|延后|晚|早|后推|往后挪)(半|"+NUM+")(?:个)?(小时|分钟|分)$");
    private static final Pattern SUFFIX=Pattern.compile(
            "(?:添加到|添加进|加到|放到|放进|放入|加入|加进|记到|记在|记入|写到|保存到|设为|安排到|录入|写进)(?:我的|手机)?(?:日历|日程)(?:里|中|表)?$");
    private static LocalDate day(String text,LocalDate now){
        if(text==null||text.equals("今天"))return now;
        if(text.equals("明天"))return now.plusDays(1);
        if(text.equals("后天"))return now.plusDays(2);
        if(text.equals("大后天"))return now.plusDays(3);
        int n="一二三四五六日".indexOf(text.charAt(text.length()-1))+1;
        if(n==0)n=7;
        if(text.startsWith("下")||text.startsWith("本")||text.startsWith("这")){
            LocalDate mon=now.with(TemporalAdjusters.previousOrSame(DayOfWeek.MONDAY));
            return mon.plusDays(n-1+(text.startsWith("下")?7:0));
        }
        return now.with(TemporalAdjusters.nextOrSame(DayOfWeek.of(n)));
    }
    private static int number(String t){
        if(t==null)return 0;
        if("半".equals(t))return 30;
        if("一刻".equals(t))return 15;
        if("三刻".equals(t))return 45;
        return Integer.parseInt(Plan.digits(t));
    }
    static String calendar(String text,Plan previous,LocalDate today){
        boolean known=previous!=null&&previous.kind==Plan.Kind.EVENT;
        if(!known&&!text.matches(".*(?:今天|明天|后天|周[一二三四五六日天]|星期[一二三四五六日天]).*"))return null;
        LocalDateTime last=known?LocalDateTime.parse(previous.value,Plan.FMT):null;
        String s=text.replaceAll("[，,\\s]","");
        if(known){
            Matcher adjust=SHIFT.matcher(s);
            if(adjust.matches()){
                String amount=adjust.group(2),unit=adjust.group(3);
                int minutes;
                if("半".equals(amount))minutes=unit.equals("小时")?30:0;
                else minutes=number(amount)*(unit.equals("小时")?60:1);
                if(minutes<1||minutes>1440)throw new IllegalArgumentException("请核对要调整的时长");
                if(adjust.group(1).matches("提前|早"))minutes=-minutes;
                return "日程 "+last.plusMinutes(minutes).format(Plan.FMT)+" "+previous.title;
            }
        }
        s=SUFFIX.matcher(s).replaceFirst("");
        Matcher p=REQUEST.matcher(s);
        if(!p.matches())return null;
        String edit=p.group(1),date=p.group(2),period=p.group(3),hour=p.group(4),
                unit=p.group(5),minute=p.group(6),title=p.group(7).trim();
        if(date==null&&edit==null)return null;
        if(edit!=null&&(!known||!title.isEmpty()))return null;
        if(date==null&&!known)return null;
        if(hour==null&&(edit==null||date==null))return null;
        if(title.isEmpty()&&edit==null)throw new IllegalArgumentException("请在时间后加上活动名称");
        if(!title.isEmpty()&&title.matches(".*(?:明天|后天|上午|下午|[0-9零一二三四五六七八九十]+[点时:]).*"))
            throw new IllegalArgumentException("一次只添加一个明确的开始时间");
        LocalDate chosen=date!=null?day(date,today):last.toLocalDate();
        LocalTime at;
        if(hour==null)at=last.toLocalTime();
        else{
            int h=number(hour),min=number(minute);
            if(":".equals(unit)&&(minute==null||!minute.matches("[0-9]{2}")))
                throw new IllegalArgumentException("请写完整的时间，例如 14:30");
            if(period!=null){
                if(h>12||h<1)throw new IllegalArgumentException("请核对时间，下午两点也可以写 14:00");
                if(period.matches("下午|晚上|傍晚|今晚")&&h!=12)h+=12;
                else if(period.equals("中午")&&h<6)h+=12;
                else if(period.equals("凌晨")&&h==12)h=0;
                if(h==12&&period.matches("晚上|今晚|早上|早晨"))
                    throw new IllegalArgumentException("请把十二点写成 00:00 或 12:00");
            }else if(h>=1&&h<12&&!":".equals(unit)){
                throw new IllegalArgumentException("请说上午还是下午，例如「明天下午两点开会」");
            }
            if(h>23||min>59)throw new IllegalArgumentException("请核对时刻");
            at=LocalTime.of(h,min);
        }
        return "日程 "+LocalDateTime.of(chosen,at).format(Plan.FMT)+" "+(edit!=null?previous.title:title);
    }
    static String timer(String text,Plan previous){
        String p=text.replaceAll("(\\d+)个半小时","$1小时30分钟").replace("半个小时","30分钟")
                .replace("半小时","30分钟").replaceAll("(\\d+)个小时","$1小时")
                .replaceAll("(\\d+)小时半","$1小时30分钟").replaceAll("(\\d+)分(?:钟)?半","$1分30秒")
                .replaceFirst("^设1个","设置").replaceFirst("^定1个","定");
        if(previous==null||previous.kind!=Plan.Kind.TIMER)return p;
        Matcher delta=Pattern.compile("^(?:再)?(多|少|增加|延长|缩短|减少|加|减)([0-9]{1,5})(秒|分钟|分|小时)$").matcher(p);
        if(!delta.matches())return p;
        int amount=Integer.parseInt(delta.group(2));
        String unit=delta.group(3);
        long change=(long)amount*(unit.equals("秒")?1:unit.equals("小时")?3600:60);
        if(delta.group(1).matches("少|缩短|减少|减"))change=-change;
        long secs=previous.amount+change;
        if(secs<=0||secs>86400)throw new IllegalArgumentException("调整后的计时范围应为 1 秒至 24 小时");
        return "计时"+secs+"秒";
    }
}
