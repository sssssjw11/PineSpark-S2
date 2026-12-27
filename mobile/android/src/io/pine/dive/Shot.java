package io.pine.dive;

import java.text.Normalizer;
import java.util.regex.*;
import android.view.Gravity;
import android.widget.*;
import static io.pine.dive.Main.*;

/** A request for the physical camera contains only mode and headcount, never the transcript. */
final class Shot {
    enum Type {
        BILL("bill","拍小票分账","对准最终实付金额，遮住姓名、单号和付款码。"),
        TIMER("timer","看包装定时","只拍有一个明确时长的烹饪说明，避开其他时间。"),
        EVENT("event","把海报放进日历","拍全活动标题、年份、日期与开始时间。");
        final String code,title,note;
        Type(String code,String title,String note){this.code=code;this.title=title;this.note=note;}
    }
    static final Pattern PEOPLE=Pattern.compile("(?<![0-9])([0-9]{1,3})个?人");
    final Type type;
    final int count;
    Shot(Type type,int count){this.type=type;this.count=count;}
    static Shot guess(String raw,Shot last){
        if(raw==null||raw.length()>140||Optics.sensitive(raw))return null;
        String clean=Normalizer.normalize(raw,Normalizer.Form.NFKC).replaceAll("[\\s,，。!?！？]","");
        if(clean.matches("^(?:地图|日程\\d|导航|去往|地图搜索).*"))return null;
        boolean bill=clean.matches("(?i).*(小票|收据|餐费单|账单|分账|分摊这顿|aa这顿|这顿怎么分).*");
        boolean event=clean.matches(".*(海报|邀请函|活动单|会议通知|活动通知).*");
        boolean timer=clean.matches(".*(包装|烹饪说明|烹调说明|袋子上|食谱上).*");
        if((bill?1:0)+(event?1:0)+(timer?1:0)>1)return null;
        if(event)return new Shot(Type.EVENT,0);
        if(timer)return new Shot(Type.TIMER,0);
        if(!bill&&(last==null||last.type!=Type.BILL||!clean.matches("^(改成|改为|换成|现在|其实是)?[零〇一二两三四五六七八九十百\\d]+个?人(分|平分|平摊)?$")))return null;
        String s=Plan.digits(clean);
        if(s.matches(".*\\d(块|元|角).*"))return null;
        Matcher n=PEOPLE.matcher(s);
        int people=3;
        if(n.find()){
            people=Integer.parseInt(n.group(1));
            if(n.find())throw new IllegalArgumentException("请确认有几个人平摊");
        }
        if(people<1||people>12)throw new IllegalArgumentException("松果读图支持 1 至 12 人");
        return new Shot(Type.BILL,people);
    }
    boolean accepts(Plan p){
        if(type==Type.BILL)return p.isShare()&&p.share().people==count;
        return p.kind==(type==Type.TIMER?Plan.Kind.TIMER:Plan.Kind.EVENT);
    }
    void amend(Main m,int delta){
        if(m.shot!=this||type!=Type.BILL)return;
        int n=count+delta;
        if(n<1||n>12)return;
        m.edit("看这张小票，"+n+"个人分");
        new Shot(Type.BILL,n).draw(m);
    }
    void draw(Main m){
        m.clearFinder();m.undoPlan=null;m.openPanel();m.plan=null;m.topic=null;m.shot=this;m.tag.setText("松果取景");
        LinearLayout card=m.stack(false);m.pad(card,16,15);card.setBackground(m.box(PAPER,22));m.put(m.preview,card,0);
        LinearLayout head=m.stack(true);m.put(card,head,1);
        m.cell(head,m.label(type.title,20,INK,true),true,0);
        m.cell(head,m.action("取消",DIM,PAPER,()->{m.stop("已取消拍照");m.closePanel();}),false,0);
        if(type==Type.BILL){
            LinearLayout line=m.stack(true);m.put(card,line,11);
            TextView minus=m.action("−",INK,PALE,()->amend(m,-1));minus.setContentDescription("减少一人");
            TextView plus=m.action("+",INK,PALE,()->amend(m,1));plus.setContentDescription("增加一人");
            minus.setEnabled(count>1);plus.setEnabled(count<12);
            TextView people=m.label(count+" 人平摊",18,INK,true);people.setGravity(Gravity.CENTER);
            minus.setMinWidth(m.dp(50));plus.setMinWidth(m.dp(50));
            m.cell(line,minus,false,0);m.cell(line,people,true,6);m.cell(line,plus,false,6);
        }
        m.put(card,m.label(type.note,15,DIM,false),17);
        m.beat=m.label("",15,INK,true);m.put(card,m.beat,17);
        if(m.paired){
            m.status("capture","已在松果选好模式，点板上的拍摄按钮。");
        }else{
            m.status("review","请先连接松果 CAM，连接后自动选好拍摄模式。");
            m.put(card,m.action("扫码连接松果",INK,LIME,m::pair),14);
        }
        m.put(card,m.label("请让松手留在前台。只同步任务类型和人数。在松果确认后，单张照片才发给面壁模型。",12,DIM,false),12);
        m.put(m.preview,m.action("结束拍摄任务",INK,PALE,()->m.stop("已结束拍摄")),11);
    }
}
