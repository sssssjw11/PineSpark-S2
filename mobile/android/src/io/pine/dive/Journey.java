package io.pine.dive;

import java.text.Normalizer;
import java.util.*;
import java.util.regex.Pattern;

/** Navigation assistance, deliberately independent of Android and its node handles. */
final class Journey {
    enum Topic {
        SLEEP("屏幕休眠时间", "选择多久后关屏", "屏幕超时|自动息屏|自动熄屏|自动锁屏|休眠|睡眠|自动关闭屏幕|屏幕休眠|休眠时间|屏幕自动关闭|屏幕自动关闭时间|息屏时间|屏幕超时时间|自动锁定|Screen timeout|Sleep|Auto screen off|Auto-lock",
                "休眠|锁屏时间|自动锁屏|黑屏|息屏|熄屏|自动关屏|屏幕超时|屏幕.{0,10}(黑|灭|暗掉|关掉|亮久|常亮)|屏保时间|亮屏时间|亮久一点|别.{0,5}黑|灭得太快|反复.{0,4}唤醒|再点.{0,7}继续看|screen timeout|auto.lock"),
        FONT("字体大小", "自己调节字的大小", "字体大小|文字大小|字号大小|字号|字体大小与粗细|字体大小和粗细|字体与显示大小|Font size|Text size",
                "字体|字号|文字大小|字.{0,6}(大|小|粗|看不清)|看不清.{0,5}字|字看着费劲|看字费劲|大字模式|font size|text size"),
        SCALE("显示大小", "自己调节屏幕内容大小", "显示大小|显示尺寸|屏幕缩放|显示缩放|显示大小与文字|显示大小和文字|Display size|Screen zoom",
                "屏幕缩放|显示大小|显示缩放|显示尺寸|图标.{0,4}(小|大)|界面.{0,4}(大|小)|display size|screen zoom"),
        DARK("深色模式", "自行决定是否开启", "深色主题|深色模式|暗色模式|深色|深色界面|暗色主题|深色背景|Dark theme|Dark mode",
                "深色模式|深色主题|夜间模式|暗色|黑色背景|黑底|深色背景|dark mode|dark theme"),
        ROTATE("自动旋转", "自己决定是否自动旋转", "自动旋转|自动旋转屏幕|屏幕自动旋转|自动旋转屏幕方向|锁定屏幕方向|方向锁定|Auto-rotate screen|Auto rotate|Auto-rotate",
                "自动旋转|屏幕.{0,5}旋转|横竖屏|锁定屏幕方向|老是横屏|自动横屏|横过来|屏幕.{0,5}跟着转|固定.{0,5}(横屏|竖屏|屏幕方向)|auto.rotate"),
        EYE("护眼模式", "自己选择时段和强度", "护眼模式|夜间模式|夜间护眼|护眼|夜灯|夜间护眼模式|护眼舒眠|Night Light|Eye comfort shield|Reading mode",
                "护眼|蓝光|夜灯|眼睛.{0,3}(累|疼|酸)|屏幕.{0,4}发黄|night light|eye comfort");
        final String title,choice;
        final Set<String> names;
        final Pattern words;
        Topic(String title,String choice,String names,String words){
            this.title=title;this.choice=choice;this.names=names(names);
            this.words=Pattern.compile(words,Pattern.CASE_INSENSITIVE);
        }
    }

    static Set<String> names(String labels){
        Set<String> keys=new HashSet<>();
        for(String s:labels.split("\\|"))keys.add(norm(s));
        return Collections.unmodifiableSet(keys);
    }
    static String norm(String s){
        return Normalizer.normalize(s==null?"":s,Normalizer.Form.NFKC)
                .toLowerCase(Locale.ROOT).replaceAll("[\\s\\u00a0\\u200b\\-–—_·&]","");
    }

    static final Set<String> DISPLAY=names("显示|显示设置|显示和亮度|显示与亮度|屏幕与亮度|屏幕和亮度|Display|Display & brightness|Display and brightness");
    static final Set<String> EXPAND=names("高级|更多显示设置|更多屏幕设置|高级设置|Advanced|More display settings");
    static final Set<String> TEXT_PAGE=names("显示大小和文字|显示大小与文本|显示大小和文本|显示大小与文字|显示尺寸和文字|文字与显示|字体和显示大小|字体与显示大小|字体设置|字体大小和样式|字体与显示|Display size and text|Display size & text|Font size and style|Text and display");
    static final Set<String> WRONG=names("声音|声音和振动|声音与振动|存储|存储空间|电池|应用|通知|蓝牙|壁纸|关于手机|位置信息|网络和互联网|系统更新|应用信息|Network & Internet|Sounds and vibration|Sound|Sound & vibration|Storage|Battery|Notifications|Bluetooth|About phone|Wallpaper|Apps");
    static final Set<String> ROOT=names("设置|系统设置|Settings");
    static final Pattern SENSITIVE=Pattern.compile("支付|转账|删除|恢复出厂|重置手机|密码|解锁|验证码|指纹|人脸识别|帐号登录|账号登录|凭据|安全性和隐私|设备管理器|USB 调试|安装未知|允许安装|无障碍权限|permission required|enter pin|factory reset|password|pay now|sign in|fingerprint",Pattern.CASE_INSENSITIVE);
    static final Pattern DURATION=Pattern.compile("^(?:\\d+(?:[.,]\\d+)?(?:秒钟?|分钟?|小时|seconds?|minutes?|hours?|sec|min|s|m|h)(?:后)?|永不|从不|不自动锁屏|never)$",Pattern.CASE_INSENSITIVE);

    static Topic guess(String raw){
        if(raw==null||raw.length()>128||SENSITIVE.matcher(raw).find())return null;
        String s=Normalizer.normalize(raw,Normalizer.Form.NFKC).toLowerCase(Locale.ROOT);
        if(s.matches("^(?:日程|日历|地图|导航到|地图搜索|去往).*"))return null;
        Topic found=null;
        for(Topic t:Topic.values())if(t.words.matcher(s).find()){
            if(found!=null)return null;
            found=t;
        }
        return found;
    }
    static boolean relevant(String raw){
        if(raw==null||raw.length()>52)return false;
        String s=norm(raw);
        if(s.isEmpty())return false;
        return DISPLAY.contains(s)||TEXT_PAGE.contains(s)||WRONG.contains(s)||ROOT.contains(s)||
                EXPAND.contains(s)||DURATION.matcher(s).matches()||matchesTopic(s);
    }
    static boolean matchesTopic(String key){
        for(Topic t:Topic.values())if(t.names.contains(key))return true;
        return false;
    }

    static final class Row {
        final String label, key;
        final int x1,y1,x2,y2;
        final boolean heading, advance, control;
        Row(String label,int x1,int y1,int x2,int y2,boolean heading,boolean advance,boolean control){
            this.label=label;key=norm(label);this.x1=x1;this.y1=y1;this.x2=x2;this.y2=y2;
            this.heading=heading;
            this.control=control;
            this.advance=advance&&!heading&&!control&&x2>x1&&y2>y1;
        }
        String stamp(){return key+"@"+x1+","+y1+","+x2+","+y2+(heading?"H":control?"C":advance?"N":"T");}
    }
    static final class Page {
        final List<Row> visible=new ArrayList<>();
        final int window;
        boolean sensitive, hasSlider, hasChoices, scrollable;
        Page(int window){this.window=window;}
        String stamp(){
            StringBuilder b=new StringBuilder().append(window).append(hasSlider).append(hasChoices);
            for(Row r:visible)b.append('|').append(r.stamp());
            return b.toString();
        }
        boolean title(Set<String> keys){
            for(Row r:visible)if(r.heading&&keys.contains(r.key))return true;
            return false;
        }
    }
    enum Mode { LOCATE, READY, MANUAL, WRONG, UNSURE, WAIT, STUCK, BLOCK, PAUSE }
    static final class Advice {
        final Mode mode;
        final Row target;
        final String text;
        final int step;
        Advice(Mode mode,Row row,String text,int step){
            this.mode=mode;target=row;this.text=text;this.step=step;
        }
        String code(){return mode.name()+"|"+text+"|"+(target==null?"":target.stamp())+"|"+step;}
    }
    final Topic topic;
    private int opens;
    private long sentAt;
    private String waitingFor;
    private String current;
    private long stableSince;
    private String lastOpened;
    private int stage;
    Journey(Topic topic){this.topic=topic;}
    private Advice advice(Mode mode,Row row,String msg){return new Advice(mode,row,msg,stage);}
    private boolean textGuide(){return topic==Topic.FONT||topic==Topic.SCALE;}

    Advice observe(Page page,long now){
        if(page.sensitive)return advice(Mode.BLOCK,null,"内容不适合引导，已停止");
        String stamp=page.stamp();
        if(!stamp.equals(current)){
            current=stamp;stableSince=now;
        }
        if(waitingFor!=null){
            if(waitingFor.equals(stamp)){
                return now-sentAt<2400?advice(Mode.WAIT,null,"等页面打开"):advice(Mode.STUCK,null,"页面没有变化，请自己点");
            }
            waitingFor=null;
        }
        if(page.title(WRONG))return advice(Mode.WRONG,null,"走到别页了，返回上一页");
        int durations=0;
        for(Row r:page.visible)if(DURATION.matcher(r.key).matches())durations++;
        boolean heading=page.title(topic.names),textTitle=page.title(TEXT_PAGE);
        if(topic==Topic.SLEEP&&durations>=2&&(heading||page.hasChoices||topic.names.contains(lastOpened))){
            stage=3;return advice(Mode.MANUAL,null,topic.choice);
        }
        boolean reached=(textGuide()&&page.hasSlider&&(heading||textTitle)) ||
                (heading&&!textGuide()&&topic!=Topic.SLEEP);
        if(reached){stage=3;return advice(Mode.MANUAL,null,topic.choice);}
        int rank=100, ties=0;
        Row best=null;
        boolean display=page.title(DISPLAY);
        for(Row r:page.visible){
            if(r.heading)continue;
            int next=100;
            if(topic.names.contains(r.key))next=0;
            else if(textGuide()&&TEXT_PAGE.contains(r.key))next=1;
            else if(page.title(ROOT)&&DISPLAY.contains(r.key))next=2;
            else if(display&&EXPAND.contains(r.key))next=3;
            if(next==100)continue;
            if(next<rank){rank=next;best=r;ties=1;}
            else if(next==rank&&!r.stamp().equals(best.stamp()))ties++;
        }
        if(ties>1)return advice(Mode.UNSURE,null,"有多个相同入口，请自己选");
        if(best==null){
            if(heading&&topic!=Topic.SLEEP){stage=3;return advice(Mode.MANUAL,null,topic.choice);}
            stage=1;
            return advice(Mode.LOCATE,null,page.scrollable?"向下滑动，找「"+topic.title+"」":"没看到目标，请返回或滚动");
        }
        stage=rank==0?2:1;
        if(rank==0&&(best.control||(topic==Topic.ROTATE||topic==Topic.DARK)||
                (textGuide()&&page.hasSlider&&textTitle))){
            stage=3;
            return advice(Mode.MANUAL,best,topic.choice);
        }
        if(!best.advance||rank==3||opens>=3||best.key.equals(lastOpened)){
            return advice(Mode.LOCATE,best,"请点「"+best.label+"」");
        }
        if(now-stableSince<380)return advice(Mode.WAIT,best,"正在核对页面");
        return advice(Mode.READY,best,"请点「"+best.label+"」");
    }
    // Confirmation is for the exact window and row shown. A changed layout cancels it.
    boolean confirm(Page refreshed,Advice displayed,long now){
        if(displayed==null||displayed.mode!=Mode.READY||!refreshed.stamp().equals(current))return false;
        Advice fresh=observe(refreshed,now);
        if(fresh.mode!=Mode.READY||!fresh.code().equals(displayed.code())||!fresh.target.advance)return false;
        waitingFor=current;
        lastOpened=displayed.target.key;
        sentAt=now;opens++;
        return true;
    }
}
