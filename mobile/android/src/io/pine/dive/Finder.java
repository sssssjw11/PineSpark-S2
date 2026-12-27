package io.pine.dive;

import android.app.AlertDialog;
import android.widget.*;
import java.util.*;
import org.json.JSONObject;
import static io.pine.dive.Main.*;

/** The recipient has no command executor. Results are an enum that opens a review only. */
final class Finder {
    enum Item {
        SLEEP("屏幕休眠时间"),FONT("字体大小"),SCALE("显示大小"),ROTATE("自动旋转"),
        DARK("深色模式"),EYE("护眼模式"),WIFI("无线网络设置"),BT("蓝牙设置"),DISPLAY("显示设置");
        final String title;
        Item(String title){this.title=title;}
    }
    final Main host;
    final String phrase;
    private final Runnable timeout=this::expired;
    Finder(Main host,String text){this.host=host;phrase=text;}
    static boolean suitable(String raw){
        return raw.length()>=3&&raw.length()<=96&&!Optics.sensitive(raw)
                &&raw.matches(".*[\\u4e00-\\u9fff].*")
                &&!raw.matches(".*(日程|日历|明天|后天|上午|下午|下周|计时|分钟|除以|打折|小票|海报|平分|分账|平摊|包装|\\d+[+×÷-]|\\d+元).*");
    }
    void choose(Item item){
        if(host.finder!=this||host.dead||!host.front||host.acting)return;
        Main m=host;
        if(item==Item.WIFI||item==Item.BT||item==Item.DISPLAY){
            m.plan=Plan.parse(item.title,null);m.showPreview();
        }else m.drawRoute(Journey.Topic.valueOf(item.name()));
    }
    void menu(){
        Item[] options=Item.values();String[] labels=new String[options.length];
        for(int i=0;i<options.length;i++)labels[i]=options[i].title;
        new AlertDialog.Builder(host).setTitle("选择一个手机设置")
            .setItems(labels,(d,i)->choose(options[i])).setNegativeButton("取消",null).show();
    }
    static void offer(Main host,String raw){
        if(host.finder!=null)host.finder.close();
        host.finder=new Finder(host,raw);
        host.finder.render(null,null);
    }
    void render(Item item,String why){
        Main m=host;m.openPanel();m.shot=null;m.plan=m.undoPlan=null;m.topic=null;m.tag.setText("找功能");
        m.status("review","核对你的需求");
        LinearLayout box=m.stack(false);m.pad(box,16,17);box.setBackground(m.box(PAPER,20));m.put(m.preview,box,0);
        LinearLayout head=m.stack(true);m.put(box,head,0);
        m.cell(head,m.label(item==null?"想找哪个功能？":"你想找的是这个吗？",18,INK,true),true,0);
        m.cell(head,m.action("收起",DIM,PAPER,()->{m.stop("已收起");m.closePanel();}),false,3);
        if(item!=null){
            m.put(box,m.label("松果建议",13,DIM,false),9);
            m.put(box,m.label(item.title,23,INK,true),5);
            m.put(box,m.action("查看操作步骤",PAPER,INK,()->choose(item)),16);
        }else{
            m.put(box,m.label(why!=null?why:"我还没听懂这句。可以挑一个设置，或让松果从你的描述里找。",14,DIM,false),8);
            if(m.paired)m.put(box,m.action("让松果帮我找设置",PAPER,INK,this::ask),15);
            else m.put(box,m.action("先连接松果",INK,LIME,m::pair),15);
        }
        m.put(box,m.action("从 9 个设置中选",INK,PALE,this::menu),8);
        m.put(m.preview,m.action("找其他应用里的入口  ·  看屏指路",INK,PALE,m::screen),9);
    }
    void ask(){
        Main m=host;
        if(!m.paired||m.finder!=this)return;
        new AlertDialog.Builder(m).setTitle("请松果帮忙理解这句话")
            .setMessage("仅把下面这句话经松果发给面壁模型，查找可能对应的手机设置。请先去掉私人信息。不会传图片或语音，也不会替你执行。\n\n「"+phrase+"」")
            .setPositiveButton("发送这句话",(d,w)->begin()).setNegativeButton("取消",null).show();
    }
    void begin(){
        Main m=host;
        if(!m.paired||!m.front||m.dead||m.finder!=this||!phrase.equals(m.request.getText().toString().trim())||!suitable(phrase))return;
        m.openPanel();m.goal=phrase;m.tag.setText("找设置");
        m.beat=m.label("",16,INK,true);m.put(m.preview,m.beat,12);
        m.status("understand","松果正在找可能对应的设置…");
        m.put(m.preview,m.action("取消",BRICK,0xffffe7d4,()->m.stop("已取消")),14);
        m.ui.postDelayed(timeout,15000);
    }
    boolean answer(JSONObject cmd){
        if(host.finder!=this||!"understand".equals(host.phase)||!host.paired||!host.front||
                cmd.optLong("revision",-1)!=host.revision)return false;
        String choice=cmd.optString("choice","");
        Item result=null;String why=null;
        if("UNKNOWN".equals(choice))why="没有找到合适的设置。你可以自己选，或让松果拍下应用界面。";
        else if("OFFLINE".equals(choice))why="松果未能联系模型。你可以直接选择设置。";
        else try{result=Item.valueOf(choice);}catch(IllegalArgumentException invalid){return false;}
        host.ui.removeCallbacks(timeout);
        render(result,why);return true;
    }
    void expired(){
        if(host.finder==this&&"understand".equals(host.phase))render(null,"等候超时，你可以在手机上选设置。");
    }
    void close(){host.ui.removeCallbacks(timeout);}
}
